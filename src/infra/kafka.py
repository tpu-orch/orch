import asyncio
import json
import logging
from datetime import timedelta

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition

from src.infra.repos.pg_repo import PostgresBookingRepository
from src.models.provider import RESULT_TOPICS, parse_result


log = logging.getLogger(__name__)


async def _consume(consumer: AIOKafkaConsumer, repo: PostgresBookingRepository) -> None:
    async for msg in consumer:
        try:
            payload = json.loads(msg.value)
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object")
            event = parse_result(msg.topic, payload)
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("Invalid event %s:%s:%s: %s", msg.topic, msg.partition, msg.offset, exc)
        else:
            await repo.record(event)
        await consumer.commit({TopicPartition(msg.topic, msg.partition): msg.offset + 1})


async def _dispatch(producer: AIOKafkaProducer, repo: PostgresBookingRepository,
                    timeout: timedelta, retry: timedelta) -> None:
    while True:
        for booking_id in await repo.active_ids():
            cmd = await repo.next_command(booking_id, timeout, retry)
            if cmd is not None:
                try:
                    await asyncio.wait_for(producer.send_and_wait(
                        cmd.topic, json.dumps(cmd.payload).encode(), key=str(booking_id).encode()), timeout=5)
                except TimeoutError:
                    log.warning("Kafka publish timed out for booking %s on %s", booking_id, cmd.topic)
        await asyncio.sleep(0.5)


async def run_worker(repo: PostgresBookingRepository, brokers: str, group: str,
                     timeout: timedelta, retry: timedelta) -> None:
    while True:
        try:
            async with AIOKafkaProducer(bootstrap_servers=brokers, acks="all") as producer:
                async with AIOKafkaConsumer(*RESULT_TOPICS, bootstrap_servers=brokers, group_id=group,
                                           enable_auto_commit=False, auto_offset_reset="earliest") as consumer:
                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(_consume(consumer, repo))
                        tasks.create_task(_dispatch(producer, repo, timeout, retry))
        except Exception:
            log.exception("Kafka worker disconnected; retrying")
        await asyncio.sleep(2)

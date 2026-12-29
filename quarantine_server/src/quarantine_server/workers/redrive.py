import os

from confluent_kafka import Consumer, TopicPartition

from quarantine_server.broker.consumer import ATTEMPTS_HEADER
from quarantine_server.broker.producer import KafkaProducer
from quarantine_server.db import Database
from quarantine_server.repository import Repository
from quarantine_server.settings import Settings

BROKER_URL = os.getenv("BROKER_URL", "localhost:9092")
DLQ_TOPIC = "runs.dlq"
TOPIC_RUNS = "runs"
GROUP_ID = "dlq_reder"
REDRIVE_ATTEMPTS = 5


def _to_text(raw: bytes | None) -> str | None:
    if raw is None:
        return None
    return raw.decode("utf-8", errors="replace").replace("\x00", "\ufffd")


def redrive(consumer, producer, db):
    metadata = consumer.list_topics(DLQ_TOPIC, timeout=5)
    partitions = [
        TopicPartition(DLQ_TOPIC, partition_id)
        for partition_id in metadata.topics[DLQ_TOPIC].partitions
    ]
    for tp in consumer.committed(partitions, timeout=5):
        low, high = consumer.get_watermark_offsets(tp, timeout=5)
        position = tp.offset if tp.offset >= 0 else low
        if position >= high:
            continue
        consumer.assign([TopicPartition(DLQ_TOPIC, tp.partition, position)])
        while position < high:
            msg = consumer.poll(1)
            if msg is None or msg.error():
                continue
            headers = dict(msg.headers() or [])
            attempts = int(headers.get(ATTEMPTS_HEADER, 0))
            if attempts >= REDRIVE_ATTEMPTS:
                with db.pool.connection() as conn:
                    Repository(connection=conn).save_broken_message(
                        dlq_partition=msg.partition(),
                        dlq_offset=msg.offset(),
                        run_id=_to_text(msg.key()),
                        value=msg.value(),
                        error=_to_text(headers.get("error")),
                        attempts=attempts,
                    )
                consumer.commit(message=msg, asynchronous=False)
                position = msg.offset() + 1
                continue
            headers[ATTEMPTS_HEADER] = str(attempts + 1)
            producer.send(value=msg.value(), key=msg.key(), headers=headers, timeout=7)
            consumer.commit(message=msg, asynchronous=False)
            position = msg.offset() + 1


def main():
    consumer = Consumer(
        {
            "bootstrap.servers": BROKER_URL,
            "group.id": GROUP_ID,
            "enable.auto.commit": False,
        }
    )
    producer = KafkaProducer(
        {
            "bootstrap.servers": BROKER_URL,
            "acks": "all",
            "enable.idempotence": True,
            "delivery.timeout.ms": 5000,
        },
        TOPIC_RUNS,
    )
    settings = Settings()
    db = Database(database_url=settings.DATABASE_URL, min_size=1, max_size=2)
    db.connect()

    try:
        redrive(consumer, producer, db)
    finally:
        db.disconnect()
        consumer.close()


if __name__ == "__main__":
    main()

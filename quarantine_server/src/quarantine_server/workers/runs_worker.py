import signal

from confluent_kafka import Consumer

from quarantine_server.broker.consumer import KafkaConsumerWorker
from quarantine_server.broker.producer import KafkaProducer
from quarantine_server.db import Database
from quarantine_server.models.create_run import RunRequest
from quarantine_server.repository import Repository
from quarantine_server.settings import Settings

TOPIC_RUNS = "runs"
DLQ_TOPIC = f"{TOPIC_RUNS}.dlq"
GROUP_ID = "runs-writer"


def main():
    settings = Settings()
    db = Database(database_url=settings.DATABASE_URL, min_size=1, max_size=2)
    db.connect()

    def save_run_handler(msg):
        run = RunRequest.model_validate_json(msg.value())
        with db.pool.connection() as conn:
            Repository(connection=conn).save_run(run)

    consumer = Consumer(
        {
            "bootstrap.servers": settings.BROKER_URL,
            "group.id": GROUP_ID,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
            "session.timeout.ms": 10_000,
            "max.poll.interval.ms": settings.CONSUMER_MAX_POLL_INTERVAL,
        }
    )
    dlq_producer = KafkaProducer(
        {
            "bootstrap.servers": settings.BROKER_URL,
            "acks": "all",
            "enable.idempotence": True,
            "delivery.timeout.ms": 15000,
        },
        DLQ_TOPIC,
    )
    worker = KafkaConsumerWorker(consumer, save_run_handler, TOPIC_RUNS, dlq_producer)
    signal.signal(signal.SIGTERM, lambda signum, frame: worker.stop())

    try:
        with consumer:
            worker.run()
    finally:
        db.disconnect()


if __name__ == "__main__":
    main()

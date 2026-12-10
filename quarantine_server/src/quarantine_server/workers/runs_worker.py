import signal
from sys import stdout

from quarantine_server.broker.consumer import KafkaConsumerWorker
from confluent_kafka import Consumer
from quarantine_server.db import Database
from quarantine_server.models.create_run import RunRequest
from quarantine_server.repository import Repository
from quarantine_server.settings import Settings

MIN_COMMIT_COUNT = 1
TOPIC_RUNS = "runs"

# logger = logging.getLogger(__name__)

def main():
    # DB
    settings = Settings()
    db = Database(
        database_url=settings.DATABASE_URL,
        min_size=1,
        max_size=2,
    )
    db.connect()

    def save_run_handler(msg):
        run = RunRequest.model_validate_json(msg.value())
        with db.pool.connection() as conn:
            Repository(connection=conn).save_run(run)

    def commit_completed(err, partitions):
        if err:
            stdout.write(str(err)+"\n")
        else:
            stdout.write("Committed partition offsets: " + str(partitions) + "\n")

    consumer_conf = {
        "bootstrap.servers": settings.BROKER_URL,
        "group.id": "runs-writer",
        "auto.offset.reset": "earliest",
        "on_commit": commit_completed,
        "enable.auto.commit": False,
    }
    
    try:
        consumer = Consumer(consumer_conf)
        worker = KafkaConsumerWorker(consumer, save_run_handler, TOPIC_RUNS)

        signal.signal(signal.SIGTERM, lambda signum, frame: worker.stop())

        with consumer:
            worker.run()
    finally:
        db.disconnect()

if __name__ == "__main__":
    main()

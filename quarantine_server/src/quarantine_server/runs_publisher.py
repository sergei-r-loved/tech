from quarantine_server.broker.producer import KafkaProducer
from quarantine_server.models.create_run import RunRequest


class RunsPublisher:
    TOPIC = "runs"

    def __init__(self, producer: KafkaProducer):
        self.producer = producer

    def publish_run(self, run: RunRequest):
        unpacked_run = run.model_dump(mode="json")
        return self.producer.publish(
            topic=self.TOPIC, message=unpacked_run, key=unpacked_run["run_id"]
        )

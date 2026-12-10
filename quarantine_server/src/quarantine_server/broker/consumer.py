from sys import stdout
from threading import Event
from time import monotonic

from confluent_kafka import KafkaException
from psycopg import DataError, IntegrityError, OperationalError
from pydantic_core import ValidationError


class KafkaConsumerWorker:
    def __init__(self, consumer, handler, topic, timeout: int = 30):
        self.consumer = consumer
        self.handler = handler
        self.topic = topic
        self.timeout = timeout
        self.stop_event = Event()

    def stop(self):
        self.stop_event.set()

    def run(self):
        # Subscribe to the topic
        self.consumer.subscribe([self.topic])
        # Consume messages
        try:
            while True:
                msg = self.consumer.poll(timeout=1)
                if msg is None:
                    continue

                if msg.error():
                    stdout.write(f"Can't handle msg.\nGot {msg.value()}\n")
                    continue

                self.process_message(msg)

        except KeyboardInterrupt:
            self.stop()
            stdout.write("Consumer interrupted by user\n")

    def process_message(self, msg):
        stdout.write(
            f"Consumed message: key={msg.key().decode('utf-8')}, "
            f"value={msg.value().decode('utf-8')}, "
            f"partition={msg.partition()}, offset={msg.offset()}\n"
        )
        start = monotonic()
        base_sleep = 1
        while monotonic() - start < self.timeout:
            if self.stop_event.is_set():
                return
            try:
                self.handler(msg)
                break
            except OperationalError as e:
                msg = f"Failed attempt\n. DB is unavailable {e}\n"
                stdout.write(msg)
                if self.stop_event.wait(base_sleep):
                    return
                base_sleep *= 2
            except (ValidationError, IntegrityError, DataError) as e:
                msg = f"Failed attempt\n. Got {e}\n"
                break
        result = self.consumer.commit(message=msg, asynchronous=False)

        for partition in result:
            if partition.error:
                raise KafkaException(partition.error)

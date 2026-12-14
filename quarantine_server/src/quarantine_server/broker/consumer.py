from sys import stdout
from threading import Event

from confluent_kafka import KafkaException
from psycopg import DataError, IntegrityError, OperationalError
from pydantic import ValidationError

MAX_BACKOFF = 30


class KafkaConsumerWorker:
    def __init__(self, consumer, handler, topic):
        self.consumer = consumer
        self.handler = handler
        self.topic = topic
        self.stop_event = Event()

    def stop(self):
        self.stop_event.set()

    def run(self):
        self.consumer.subscribe([self.topic])
        try:
            while not self.stop_event.is_set():
                msg = self.consumer.poll(timeout=1)
                if msg is None:
                    continue
                if msg.error():
                    stdout.write(f"Kafka error: {msg.error()}\n")
                    continue
                if self.process_message(msg):
                    self.commit(msg)
        except KeyboardInterrupt:
            stdout.write("Consumer interrupted by user\n")

    def process_message(self, msg) -> bool:
        stdout.write(
            f"Consumed: partition={msg.partition()}, offset={msg.offset()}, "
            f"key={msg.key()}\n"
        )
        backoff = 1
        while not self.stop_event.is_set():
            try:
                self.handler(msg)
                return True
            except OperationalError as e:
                stdout.write(f"DB unavailable, retry in {backoff} s: {e}\n")
                self.stop_event.wait(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)
            except (ValidationError, IntegrityError, DataError) as e:
                stdout.write(f"Bad message skipped: {e}\n")
                return True
        return False

    def commit(self, msg):
        for partition in self.consumer.commit(message=msg, asynchronous=False):
            if partition.error:
                raise KafkaException(partition.error)

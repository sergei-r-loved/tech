from sys import stdout
from threading import Event
from time import monotonic

from confluent_kafka import KafkaException
from psycopg import DataError, IntegrityError, OperationalError
from pydantic import ValidationError

MAX_BACKOFF = 15
ATTEMPTS_HEADER = "redrive_attempts"


class KafkaConsumerWorker:
    def __init__(self, consumer, handler, topic, dlq_producer):
        self.consumer = consumer
        self.dlq_producer = dlq_producer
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
                    self.consumer.resume(self.consumer.assignment())
                    self.commit(msg)
        except KeyboardInterrupt:
            stdout.write("Consumer interrupted by user\n")

    def _process_broken_message(self, msg, error) -> bool:
        backoff = 1
        while not self.stop_event.is_set():
            try:
                headers = {
                    "original_partition": str(msg.partition()),
                    "original_offset": str(msg.offset()),
                    "error": str(error),
                }
                attempts = dict(msg.headers() or []).get(ATTEMPTS_HEADER)
                if attempts is not None:
                    headers[ATTEMPTS_HEADER] = attempts

                self.dlq_producer.send(
                    value=msg.value(),
                    key=msg.key(),
                    headers=headers,
                    timeout=7,
                )
                return True
            except (KafkaException, TimeoutError) as e:
                self.consumer.pause(self.consumer.assignment())

                stdout.write(f"DLQ unavailable, retry in {backoff} s: {e}\n")
                deadline = monotonic() + backoff
                while not self.stop_event.is_set() and monotonic() < deadline:
                    self.consumer.poll(1)
                backoff = min(backoff * 2, MAX_BACKOFF)
        return False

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
                self.consumer.pause(self.consumer.assignment())

                stdout.write(f"DB unavailable, retry in {backoff} s: {e}\n")
                deadline = monotonic() + backoff
                while not self.stop_event.is_set() and monotonic() < deadline:
                    self.consumer.poll(1)
                backoff = min(backoff * 2, MAX_BACKOFF)
            except (ValidationError, IntegrityError, DataError) as e:
                if self._process_broken_message(msg, e):
                    return True
        return False

    def commit(self, msg):
        for partition in self.consumer.commit(message=msg, asynchronous=False):
            if partition.error:
                raise KafkaException(partition.error)

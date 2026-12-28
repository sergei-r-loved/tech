import json
from sys import stdout
from threading import Event
from time import monotonic

from confluent_kafka import KafkaException, Message, Producer


class KafkaProducer:
    def __init__(self, config: dict, topic: str):
        self.producer = Producer(config)
        self.topic = topic

    def send(
        self,
        value: bytes,
        key,
        timeout=1.8,
        headers: dict | None = None,
    ):
        delivered = Event()
        result = {}

        def delivery_callback(err, msg):
            result["error"] = err
            result["message"] = msg
            if err:
                stdout.write(f"Message failed delivery: {err}\n")
            else:
                stdout.write(
                    f"Message delivered to {msg.topic()} [{msg.partition()}] @ offset {msg.offset()}\n"
                )
            delivered.set()
        
        self.producer.produce(
            topic=self.topic,
            key=key,
            value=value,
            callback=delivery_callback,
            headers=headers,
        )
        deadline = monotonic() + timeout

        while not delivered.is_set():
            remaining = deadline - monotonic()

            if remaining < 0:
                raise TimeoutError("Kafka delivery timeout")
            self.producer.poll(min(0.1, remaining))

        if result["error"]:
            raise KafkaException(result["error"])
        return result["message"]

    def publish(self, message: dict, key: str | None = None, timeout=1.8) -> Message:
        value = json.dumps(message).encode("utf-8")
        return self.send(value, key, timeout)

    def flush(self, timeout: float = 5) -> int:
        return self.producer.flush(timeout)

import socket
from sys import stdout

from confluent_kafka import Producer

TOPIC_RUNS = "runs"

# logger = logging.getLogger(__name__)

producer_conf = {
    "bootstrap.servers": "localhost:9092",
    "client.id": socket.gethostname(),
}


def delivery_callback(err, msg):
    if err:
        stdout.write(f"Message failed delivery: {err}")
    else:
        
        stdout.write(
            f"Message delivered to {msg.topic()} [{msg.partition()}] @ offset {msg.offset()}"
        )

def produce(key: str, value):
    with Producer(producer_conf) as producer:
        producer.produce(
            TOPIC_RUNS,
            key=f"{key}",
            value=value.encode("utf-8"),
            callback=delivery_callback,
        )
        # Poll for delivery callbacks
        return producer.poll(0)



if __name__ == "__main__":
    produce("dasdsadsad", "hui")
import os

from confluent_kafka import Consumer, TopicPartition

from quarantine_server.broker.producer import KafkaProducer

KAFKA_URL = os.getenv("KAFKA_URL", "localhost:9092")
DLQ_TOPIC = "runs.dlq"
TOPIC_RUNS = "runs"


def dlq_messages(consumer, producer):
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
            producer.send(value=msg.value(), key=msg.key(), timeout=20)
            consumer.commit(message=msg, asynchronous=False)
            position = msg.offset() + 1


if __name__ == "__main__":
    c = Consumer(
        {
            "bootstrap.servers": KAFKA_URL,
            "group.id": "dlq_reder",
            "enable.auto.commit": False,
        }
    )
    producer = KafkaProducer(
        {
            "bootstrap.servers": KAFKA_URL,
            "acks": "all",
            "enable.idempotence": True,
            "delivery.timeout.ms": 1500,  # maximum waiting for plugin
        },
        TOPIC_RUNS,
    )

    dlq_messages(c, producer)

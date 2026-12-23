import os

from confluent_kafka import Consumer, TopicPartition

from quarantine_server.broker.producer import KafkaProducer

KAFKA_URL = os.getenv("KAFKA_URL", "localhost:9092")
DLQ_TOPIC = "runs.dlq"
TOPIC_RUNS = "runs"


def dlq_messages(consumer):
    messages = []
    partitions = consumer.list_topics(DLQ_TOPIC, timeout=5).topics[DLQ_TOPIC].partitions
    for partinion_id in partitions:
        partition = TopicPartition(DLQ_TOPIC, partinion_id)
        low, high = c.get_watermark_offsets(partition)

        partition.offset = low
        consumer.assign([partition])

        while True:
            msg = c.poll(1)

            if msg is None:
                continue
            if msg.error():
                continue
            if msg.key():
                messages.append(msg)
            if msg.offset() >= high - 1:
                break
    return messages


def send_messages_to_runs(producer, msg):

    producer.send(value=msg.value(), key=msg.key(), timeout=20)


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

    messages = dlq_messages(c)
    if messages:
        for msg in messages:
            send_messages_to_runs(producer, msg)
            c.commit(message=msg, asynchronous=False)

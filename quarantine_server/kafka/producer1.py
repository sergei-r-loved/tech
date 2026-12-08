import socket
import sys

from confluent_kafka import Producer, Consumer, KafkaException

TOPIC = "runs"
MIN_COMMIT_COUNT = 1
conf_producer = {
    "bootstrap.servers": "localhost:9092",
    "client.id": socket.gethostname(),
}
p = Producer(conf_producer)


def delivery_callback(err, msg):
    if err:
        sys.stderr.write("%% Message failed delivery: %s\n" % err)
    else:
        sys.stderr.write(
            "%% Message delivered to %s [%d] @ %d\n"
            % (msg.topic(), msg.partition(), msg.offset())
        )


try:
    # Produce line (without newline)
    p.produce(TOPIC, "huy", key="some_key_123", callback=delivery_callback)

except BufferError:
    sys.stderr.write(
        "%% Local producer queue is full (%d messages awaiting delivery): try again\n"
        % len(p)
    )

# Serve delivery callback queue.
# NOTE: Since produce() is an asynchronous API this poll() call
#       will most likely not serve the delivery callback for the
#       last produce()d message.
p.poll(0)

p.flush()

## consumer --- ##


def commit_completed(err, partitions):
    if err:
        print(str(err))
    else:
        print("Committed partition offsets: " + str(partitions))


conf_consumer = {
    "bootstrap.servers": "localhost:9092",
    "group.id": "foo",
    "auto.offset.reset": "earliest",
    "on_commit": commit_completed,
    "enable.auto.commit": True,
    "enable.auto.offset.store": False,
}
consumer = Consumer(conf_consumer)

running = True


def consume_loop(consumer, topics):
    try:
        consumer.subscribe(topics)

        msg_count = 0
        while running:
            msg = consumer.poll(timeout=1.0)
            if msg is None:
                continue

            if msg.error():
                raise KafkaException(msg.error())
            else:
                sys.stderr.write(
                    '%% %s [%d] at offset %d with key %s:\n'
                    % (msg.topic(), msg.partition(), msg.offset(), str(msg.key()))
                )
                print(msg.value())
                msg_count += 1
                # if msg_count % MIN_COMMIT_COUNT == 0:
                #     consumer.commit(asynchronous=False)
                consumer.store_offsets(message=msg)
    finally:
        consumer.close()


def shutdown():
    global running
    running = False

# consume_loop(consumer, [TOPIC])
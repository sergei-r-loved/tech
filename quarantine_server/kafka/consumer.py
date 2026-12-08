from random import randint
from sys import stdout
from time import sleep

from confluent_kafka import Consumer, KafkaError, KafkaException


MIN_COMMIT_COUNT = 1
TOPIC_RUNS = "runs"

# logger = logging.getLogger(__name__)


def commit_completed(err, partitions):
    if err:
        stdout.write(str(err))
    else:
        stdout.write("Committed partition offsets: " + str(partitions))


consumer_conf = {
    "bootstrap.servers": "localhost:9092",
    "group.id": "foo",
    "auto.offset.reset": "earliest",
    "on_commit": commit_completed,
    "enable.auto.commit": False,
    "enable.auto.offset.store": False,
}


def main():
    with Consumer(consumer_conf) as consumer:
        # Subscribe to the topic
        consumer.subscribe([TOPIC_RUNS])

        # Consume messages
        try:
            while True:
                msg = consumer.poll(timeout=1)
                if msg is None:
                    continue

                stdout.write(
                    f"Consumed message: key={msg.key().decode('utf-8')}, "
                    f"value={msg.value().decode('utf-8')}, "
                    f"partition={msg.partition()}, offset={msg.offset()}\n"
                )
                while True:
                    try:
                        stdout.write("Trying write to db\n")
                        res = randint(1, 2)
                        stdout.write(f"DB IS {res}\n")
                        if res == 1:
                            stdout.write("Write to db\n")
                            break
                        else:
                            raise ValueError       
                    except ValueError:
                        stdout.write("Wait DB\n")
                        sleep(2)
                result = consumer.commit(message=msg, asynchronous=False)

                for partition in result:
                    if partition.error:
                        raise KafkaException(partition.error)
        except KeyboardInterrupt:
            stdout.write("Consumer interrupted by user")


if __name__ == "__main__":
    main()

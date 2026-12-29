import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from uuid import uuid4

import httpx
from helpers import (
    CONSUMER,
    count,
    dlq_messages,
    make_run,
    restart_count,
    rewind_offsets,
    run_redrive,
)

from quarantine_server.broker.consumer import ATTEMPTS_HEADER
from quarantine_server.workers.redrive import REDRIVE_ATTEMPTS

N_TESTS = 5  # тестов в одном батче
REPO = "kafka_intake"


def post_run(lb_url: str, run_id: str) -> int:
    run = asdict(make_run(run_id, REPO, N_TESTS))
    return httpx.post(f"{lb_url}/v1/runs", json=run, timeout=5).status_code


def total(db, table: str) -> int:
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_buffer_while_consumer_down(db, lb_url, lag, consumer):
    batches = 50
    consumer.stop()

    run_ids = [str(uuid4()) for _ in range(batches)]
    statuses = [post_run(lb_url, run_id) for run_id in run_ids]

    assert statuses == [202] * batches, "приём не должен зависеть от консьюмера"
    with db() as conn:
        assert count(conn, "run", run_ids) == 0, (
            "консьюмер лежит - в базе ничего не должно быть"
        )
    peak = lag()
    assert peak >= batches, f"батчи должны ждать в топике, лаг {peak}"

    consumer.start()
    seconds = lag.wait_zero(timeout=30)
    print(f"\nлаг {peak}, разобран за {seconds:.1f} с после старта консьюмера")

    with db() as conn:
        assert count(conn, "run", run_ids) == batches
        assert count(conn, "result", run_ids) == batches * N_TESTS


def test_same_run_id_from_10_threads_one_row(db, lb_url, lag):
    threads = 10
    run_id = str(uuid4())
    barrier = threading.Barrier(threads)

    def post(_):
        barrier.wait()  # все 10 стартуют разом, через балансировщик — на обе копии
        return post_run(lb_url, run_id)

    with ThreadPoolExecutor(threads) as pool:
        statuses = list(pool.map(post, range(threads)))

    assert statuses == [202] * threads
    lag.wait_zero()
    with db() as conn:
        assert count(conn, "run", [run_id]) == 1
        assert count(conn, "result", [run_id]) == N_TESTS


def test_redelivery_writes_nothing_new(db, lb_url, lag, consumer):
    run_id = str(uuid4())
    assert post_run(lb_url, run_id) == 202
    lag.wait_zero()
    with db() as conn:
        runs_before, results_before = total(conn, "run"), total(conn, "result")

    stop_seconds = consumer.stop()
    assert stop_seconds < 5, (
        f"остановка заняла {stop_seconds:.1f} с — SIGTERM не обработан"
    )

    rewind_offsets()
    redelivered = lag()
    assert redelivered > 0, "после отката консьюмер должен получить сообщения заново"

    consumer.start()
    lag.wait_zero(timeout=60)
    print(f"\nперечитано {redelivered} сообщений")

    with db() as conn:
        assert total(conn, "run") == runs_before
        assert total(conn, "result") == results_before, (
            "дубли в result: повторная доставка не идемпотентна"
        )


def test_kill_consumer_under_load(db, lb_url, lag, consumer):
    stop = threading.Event()
    sent: list[tuple[str, int]] = []
    lock = threading.Lock()

    def load():
        while not stop.is_set():
            run_id = str(uuid4())
            status = post_run(lb_url, run_id)
            with lock:
                sent.append((run_id, status))
            time.sleep(0.05)

    with ThreadPoolExecutor(10) as pool:
        workers = [pool.submit(load) for _ in range(10)]
        time.sleep(2)
        consumer.kill()
        time.sleep(3)
        stop.set()
        for w in workers:
            w.result()

    run_ids = [r for r, _ in sent]
    assert {s for _, s in sent} == {202}, "приём не должен зависеть от консьюмера"
    with db() as conn:
        assert count(conn, "run", run_ids) < len(run_ids), (
            "часть батчей должна ждать в топике"
        )

    consumer.start()
    seconds = lag.wait_zero(timeout=90)
    print(f"\nбатчей {len(run_ids)}, лаг разобран за {seconds:.1f} с после старта")
    with db() as conn:
        assert count(conn, "run", run_ids) == len(run_ids)
        assert count(conn, "result", run_ids) == len(run_ids) * N_TESTS


def test_batch_dubled_nodeid_message_sent_to_dlq(db, lb_url, lag):
    run = make_run(str(uuid4()), REPO, 2)
    run.tests[0].nodeid = run.tests[1].nodeid
    assert (
        httpx.post(f"{lb_url}/v1/runs", json=asdict(run), timeout=5).status_code == 202
    )
    lag.wait_zero(timeout=30)

    messages = dlq_messages(run.run_id)
    assert len(messages) == 1
    assert json.loads(messages[0].value())["run_id"] == run.run_id
    assert b"result_pkey" in dict(messages[0].headers())["error"]
    with db() as conn:
        assert count(conn, "run", [run.run_id]) == 0, "transaction must be rolledback"
        assert count(conn, "result", [run.run_id]) == 0


def test_broken_and_valid_batches_simiotenesly(db, test_producer, lag):
    producer = test_producer("runs")
    run_id = str(uuid4())
    value = b"not json"
    broken_run = value
    valid_run = make_run(run_id, REPO, 2)

    producer.send(value=broken_run, key=run_id)
    producer.publish(asdict(valid_run), key=run_id)
    lag.wait_zero(timeout=30)

    messages = dlq_messages(run_id)
    assert len(messages) == 1
    assert messages[0].value() == value
    assert b"1 validation error" in dict(messages[0].headers())["error"]
    with db() as conn:
        assert count(conn, "run", [run_id]) == 1


def test_messages_not_in_dlq_when_db_down(db, lb_url, lag, db_container):
    restarts = restart_count(CONSUMER)
    db_container.stop()
    run_id = str(uuid4())
    assert post_run(lb_url, run_id) == 202

    time.sleep(30)  # дольше max.poll.interval.ms стенда (15 с)
    db_container.start()
    lag.wait_zero(timeout=30)

    assert dlq_messages(run_id) == [], "отказ базы — не яд, в DLQ не место"
    assert restart_count(CONSUMER) == restarts, "консьюмер должен ждать, а не падать"
    with db() as conn:
        assert count(conn, "run", [run_id]) == 1


def test_redrive_messages_from_dlq_to_runs(db, lag, test_producer):
    tests_count = 2
    producer = test_producer("runs.dlq")
    run_id = str(uuid4())
    valid_run = make_run(run_id, REPO, tests_count)
    producer.publish(asdict(valid_run), key=run_id)
    messages = dlq_messages(run_id)
    assert len(messages) == 1

    run_redrive()

    lag.wait_zero(timeout=30)

    with db() as conn:
        assert count(conn, "run", [run_id]) == 1
        assert count(conn, "result", [run_id]) == tests_count


def test_redrive_messages_to_db_when_retries_exhaust(db, lag, test_producer):
    run_id = str(uuid4())
    value = b"\xff not json"
    test_producer("runs").send(value=value, key=run_id)

    for returned in range(REDRIVE_ATTEMPTS + 1):
        lag.wait_zero(timeout=30)
        messages = dlq_messages(run_id)
        assert len(messages) == returned + 1
        attempts = max(int(dict(m.headers()).get(ATTEMPTS_HEADER, 0)) for m in messages)
        assert attempts == returned, "счётчик должен расти с каждым redrive"
        with db() as conn:
            assert count(conn, "broken_messages", [run_id]) == 0

        run_redrive()

    lag.wait_zero(timeout=30)
    assert len(dlq_messages(run_id)) == REDRIVE_ATTEMPTS + 1, "больше не ходит по кругу"
    with db() as conn:
        rows = conn.execute(
            "SELECT value, error, attempts FROM broken_messages WHERE run_id = %s",
            (run_id,),
        ).fetchall()
        assert count(conn, "run", [run_id]) == 0
    assert len(rows) == 1
    saved_value, error, saved_attempts = rows[0]
    assert saved_value == value
    assert "1 validation error" in error
    assert saved_attempts == REDRIVE_ATTEMPTS

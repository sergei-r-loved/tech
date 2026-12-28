import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from helpers import count, make_run

from quarantine_plugin.plugin import _post_result

N_TESTS = 20  # тестов в одном батче
WORKERS = 8
PAUSE = 0.05  # между батчами одного потока
WARMUP = 2  # секунд нагрузки до отказа
AFTER = 3  # секунд нагрузки на одной копии


def test_kill_app1_under_load(db, lb_url, lag, kill_app1, failed_attempts):
    stop = threading.Event()
    sent: list[tuple[str, bool, object]] = []
    lock = threading.Lock()

    def load():
        while not stop.is_set():
            run_id = str(uuid4())
            ok, status = _post_result(make_run(run_id, "failover", N_TESTS), lb_url)
            with lock:
                sent.append((run_id, ok, status))
            time.sleep(PAUSE)

    with ThreadPoolExecutor(WORKERS) as pool:
        workers = [pool.submit(load) for _ in range(WORKERS)]
        time.sleep(WARMUP)
        seconds_to_down = kill_app1()  # блокирует, пока HAProxy не пометит app1 DOWN
        time.sleep(AFTER)
        stop.set()
        for w in workers:
            w.result()  # исключение из потока всплывёт здесь, а не потеряется

    run_ids = [r for r, _, _ in sent]
    print(
        f"\nбатчей {len(sent)}, до DOWN {seconds_to_down:.1f} с, "
        f"упало до ретрая {dict(failed_attempts)}, "
        f"итоговые статусы {Counter(str(s) for _, _, s in sent)}"
    )

    lost = [(r, s) for r, ok, s in sent if not ok]
    assert not lost, f"не доставлены после всех ретраев: {len(lost)}, первые {lost[:3]}"
    assert {s for _, _, s in sent} == {202}

    lag.wait_zero()  # запись в базу теперь асинхронная — ждём консьюмера
    with db() as conn:
        assert count(conn, "run", run_ids) == len(run_ids)
        assert count(conn, "result", run_ids) == len(run_ids) * N_TESTS

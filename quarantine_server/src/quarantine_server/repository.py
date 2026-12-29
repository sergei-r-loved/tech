from psycopg import Connection

from quarantine_server.models.create_run import RunRequest, RunTest


class Repository:
    def __init__(self, connection) -> None:
        self.conn: Connection = connection

    def save_run(self, run: RunRequest) -> bool:
        query = """
            INSERT INTO run (run_id, repo, commit, started_at, branch, ci_url)
            VALUES (%(run_id)s, %(repo)s, %(commit)s, %(started_at)s, %(branch)s, %(ci_url)s)
            ON CONFLICT (run_id) DO NOTHING
            RETURNING run_id
        """
        with self.conn.transaction(), self.conn.cursor() as cur:
            result = cur.execute(
                query,
                (run.model_dump(exclude={"tests"})),
            ).fetchone()
            if not result:
                return False
            tests = []
            for t in run.tests:
                test = t.model_dump()
                test["run_id"] = run.run_id
                tests.append(test)
            cur.executemany(
                "INSERT INTO result (run_id, nodeid, status, quarantined, duration, traceback) values (%(run_id)s, %(nodeid)s, %(status)s, %(quarantined)s, %(duration)s, %(traceback)s)",
                tests,
            )
        return True

    def get_run_by_run_id(self, run_id: str) -> RunRequest | None:
        query_run = """
        SELECT run_id, repo, commit, branch, started_at, ci_url FROM run WHERE run_id = %(run_id)s"""
        query_result = """
        SELECT run_id, nodeid, status, quarantined, duration, traceback FROM result WHERE run_id = %(run_id)s ORDER BY nodeid
        """
        with self.conn.cursor() as cur:
            run = cur.execute(
                query_run,
                {"run_id": run_id},
            ).fetchone()
            if run is None:
                return None
            result = cur.execute(
                query_result,
                {"run_id": run_id},
            ).fetchall()
            tests = [RunTest.model_validate(test) for test in result]
            run["tests"] = tests
            run = RunRequest.model_validate(run)
            return run

    def get_flaky_by_repo(self, repo: str, days: int):
        query = """
        SELECT r.commit, re.nodeid FROM run r JOIN result re ON r.run_id = re.run_id
        WHERE r.repo = %(repo)s
        AND re.quarantined = False
        AND re.status = 'failed'
        AND r.started_at >= NOW() - make_interval(days => %(days)s) 
        AND EXISTS(
            SELECT 1 FROM run r2 JOIN result re2 ON r2.run_id = re2.run_id
            WHERE re2.status = 'passed'
            AND re2.quarantined = False
            AND r2.started_at >= NOW() - make_interval(days => %(days)s)
            AND re2.nodeid = re.nodeid
            AND r2.repo = r.repo
            AND r2.commit = r.commit)
        GROUP BY (re.nodeid, r.commit)
        """
        with self.conn.cursor() as cur:
            result = cur.execute(query, {"repo": repo, "days": days}).fetchall()
            return result

    def save_broken_message(
        self,
        *,
        dlq_partition: int,
        dlq_offset: int,
        run_id: str | None,
        value: bytes | None,
        error: str | None,
        attempts: int,
    ) -> None:
        query = """
            INSERT INTO broken_messages
                (dlq_partition, dlq_offset, run_id, value, error, attempts)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (dlq_partition, dlq_offset) DO NOTHING
        """
        with self.conn.transaction():
            self.conn.execute(
                query, (dlq_partition, dlq_offset, run_id, value, error, attempts)
            )

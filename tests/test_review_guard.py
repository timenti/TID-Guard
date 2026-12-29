"""Only disposable rows and simulated guest lifecycle. No live Guard server."""
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, AsyncMock

import guard_history as history
import guard_visits as visits


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(history.__file__).resolve(),Path(__file__).resolve().parents[1]/'guard/guard_history.py')
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log=history.History.__new__(history.History)
        self.log.file=Path(tmp.name)/'events.db'
        self.log.last={}
        self.log.failed=False
        with closing(sqlite3.connect(self.log.file)) as db:
            db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT,stamp,kind,who,role,ip,note,main INTEGER)")

    def test_batch_order_duplicates_invalid_then_replay(self):
        rows=[[3,1800000001,'share_ok'],[4,0,'mode_off'],[2,1800000001,'mode_read'],
              [1,1800000000,'s3_ok'],[2,1800000001,'mode_read'],[[],0,'unknown']]
        self.log.import_files(rows)
        self.log.import_files(list(reversed(rows)))
        self.assertEqual([x[2] for x in history.page(self.log.file)],['Storage','S3','S3'])
        self.log.import_files([[4,1800000002,'mode_off']])
        self.assertEqual(len(history.page(self.log.file)),4)

    def test_minor_retry_after_transient_write_fault(self):
        with patch.object(history.sqlite3,'connect',side_effect=sqlite3.OperationalError('busy')):
            self.log.write('sample',minor=True)
        self.assertTrue(self.log.failed)
        self.log.write('sample',minor=True)
        self.log.write('sample',minor=True)
        self.assertEqual(len(history.page(self.log.file)),1)
        self.assertFalse(self.log.failed)

    def test_session_without_start_has_no_fabricated_duration(self):
        self.log.write('Выход',note='shutdown')
        self.assertEqual(history.page(self.log.file)[0][6],'Остановка Guard')


class GuestLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_close_tracking_and_release(self):
        v=visits.Visitors(SimpleNamespace())
        finish=asyncio.Event()
        async def close(reason):
            self.assertEqual(reason,'visit_denied')
            await finish.wait()
        ch=SimpleNamespace(closing=False,deadline=visits.time.monotonic()+10,close=AsyncMock(side_effect=close))
        v.pending=ch
        v.reject()
        v.reject()
        self.assertIsNone(v.pending)
        await asyncio.sleep(0)
        self.assertEqual(len(v._closing_tasks),1)
        finish.set()
        await asyncio.gather(*v._closing_tasks)
        self.assertFalse(v._closing_tasks)
        ch.close.assert_awaited_once()

    async def test_guest_cooldown_lift_and_independence(self):
        g=visits.VisitLimit()
        ip='192.0.2.1'
        for t in (10,80,90000):
            self.assertTrue(all(g.accept(ip,t) for _ in range(4)))
            self.assertFalse(g.accept(ip,t))
            self.assertFalse(g.accept(ip,t+5))
            self.assertTrue(g.accept('192.0.2.2',t))
        self.assertFalse(g.accept(ip,900000))
        self.assertTrue(g.lift(ip))
        self.assertTrue(g.accept(ip,900001))

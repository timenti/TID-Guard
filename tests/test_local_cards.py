from pathlib import Path
import importlib.util
import os
import string
import sys
import tempfile
import unittest

PANEL=Path(__file__).resolve().parents[1]/'guard'/'panel'
sys.path.insert(0,str(PANEL))
from local_cards import Notebook, Locked
from keyboard_ui import ROWS, Editor
sys.path.remove(str(PANEL))


class CardTests(unittest.TestCase):
    def test_keyboard(self):
        rows=[row for layout in ROWS.values() for row in layout]
        editor=Editor('test')
        editor.change(' ',1)
        offered=''.join(rows)+editor.value
        self.assertFalse(set(string.printable[:-5]+'ёяъ ') - set(offered+offered.upper()))
        self.assertLessEqual(max(map(len,rows)),12)

    @unittest.skipUnless(importlib.util.find_spec('cryptography'),'install cryptography for local panel tests')
    def test_local_store_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'panel'
            host='a'*32
            master='sample only '+os.urandom(8).hex()
            login='unit-test-account'
            value='  Пример '+os.urandom(8).hex()+' ! '
            book=Notebook(host,root)
            with self.assertRaises(Locked):book.open('short')
            book.open(master)
            book.save([dict(login=login,password=value)])
            raw=book.path.read_bytes()
            for item in (master,login,value):
                self.assertNotIn(item.encode(),raw)
            if os.name=='posix':
                self.assertEqual(root.stat().st_mode&0o777,0o700)
                self.assertEqual(book.path.stat().st_mode&0o777,0o600)
            book.close()
            self.assertFalse(book.rows)
            with self.assertRaises(Locked):book.save([])
            book=Notebook(host,root)
            with self.assertRaises(Locked):book.open(master+'x')
            self.assertFalse(book.rows)
            book.open(master)
            self.assertEqual(book.rows[0]['password'],value)
            other=Notebook('b'*32,root)
            other.path.write_bytes(raw)
            if os.name=='posix':other.path.chmod(0o600)
            with self.assertRaises(Locked):Notebook('b'*32,root).open(master)
            with self.assertRaises(Locked):book.save(book.rows*2)
            book.save([dict(login=login,password=value+'x')])
            second=Notebook(host,root)
            second.open(master)
            self.assertEqual(second.rows[0]['password'],value+'x')
            second.save([])
            with self.assertRaises(Locked):book.save([])
            raw=second.path.read_bytes()
            second.path.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
            with self.assertRaises(Locked):Notebook(host,root).open(master)

if __name__=='__main__':unittest.main()

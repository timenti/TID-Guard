"""Host-side tests for the local V5 card and unlock transaction."""
import importlib.util
import json
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from PIL import ImageDraw

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "server"))
import pc_unlock_v5 as unlock
from pc_access_v5 import Refuse, Sample
import pc_panel_v5 as panel
import pc_console_v5 as observer
import os
from types import SimpleNamespace


class LocalTempStorage(unittest.TestCase):
    """Keep actual file IO. Only simulate Linux metadata calls on Windows."""
    def setUp(self):
        if os.name!='nt':
            return
        api=SimpleNamespace(**vars(os))
        api.fchmod=lambda fd,mode:self.assertEqual(mode,0o600)
        def open_path(path,flags,*args,**kwargs):
            if Path(path).is_dir() and flags==os.O_RDONLY:
                # Windows cannot fsync a directory using a CRT descriptor.
                return os.open(os.devnull,os.O_RDONLY)
            return os.open(path,flags|os.O_BINARY,*args,**kwargs)
        api.open=open_path
        api.fsync=lambda fd:None if os.isatty(fd) else os.fsync(fd)
        mock=patch.object(unlock,'os',api)
        mock.start()
        self.addCleanup(mock.stop)


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "cryptography is required")
class CardVaultTests(LocalTempStorage):
    def test_device_bound_card_hides_values_and_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            host = "a" * 32
            book = unlock.CardVault(host, root)
            book.open()
            book.save([{"login": "Timenti Auto", "password": "1234!Ab"}])
            raw = book.path.read_bytes()
            self.assertNotIn(b"Timenti Auto", raw)
            self.assertNotIn(b"1234!Ab", raw)
            book.close()
            reopened = unlock.CardVault(host, root)
            reopened.open()
            self.assertEqual(reopened.find("timenti   auto")["password"], "1234!Ab")
            self.assertEqual(reopened.public_rows(), [{"login": "Timenti Auto"}])

    def test_default_profile_requires_one_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "No local PC"):
                unlock.resolve_profile(root=root)
            for host in ("a" * 32, "b" * 32):
                card = unlock.CardVault(host, root)
                card.open()
                card.save([])
            with self.assertRaisesRegex(ValueError, "Several local PCs"):
                unlock.resolve_profile(root=root)


def proof(**updates):
    values = dict(version=1, verified=True, hid_used=False, provider_ready=False, state="logon",
                  no_user_token=True, unique_login_sid="S-1-5-21-99", session_id=3,
                  observed_at_ms=9900, target_id="test-controller")
    values.update(updates)
    return json.dumps(values).encode()


def console():
    return observer.parse(proof(), 10000)


class ConsoleTests(unittest.TestCase):
    def test_incomplete_installed_hid_sends_nothing_even_for_space(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        old=SimpleNamespace(report=Mock(),mouse=Mock(),endpoint=Mock())
        with patch.dict(sys.modules,{"nanokvm_hid":old}):
            with self.assertRaisesRegex(Refuse,"hid_release_unavailable"):
                unlock._hid_keyboard_text(" ")
            with self.assertRaisesRegex(Refuse,"hid_release_unavailable"):
                unlock._hid_wake()
        old.report.assert_not_called()
        old.endpoint.assert_not_called()
        old.mouse.assert_not_called()

    def test_panel_identity_is_not_a_public_capability(self):
        import pc_binding_v5 as binding
        for uid,group in ((1000,"0::/system.slice/tid-panel.service"),(0,"0::/system.slice/other.service")):
            with patch.object(binding,"_peer",return_value=(17,uid,0)), \
                 patch.object(Path,"read_text",return_value=group), \
                 patch.object(unlock,"observe",side_effect=AssertionError):
                with self.assertRaisesRegex(Refuse,"panel_only"):
                    binding.panel_observation(None,{"profile_id":"a"*32})
        with patch.object(binding,"_peer",return_value=(17,0,0)), \
             patch.object(Path,"read_text",return_value="0::/system.slice/tid-panel.service"), \
             patch.object(unlock,"observe",side_effect=console):
            tags=binding.panel_observation(None,{"profile_id":"a"*32})
        self.assertEqual(set(tags),{"session","binding"})
        self.assertNotIn("S-1-",str(tags))
        self.assertEqual(tags["binding"],unlock._digest("a"*32,"test-controller","S-1-5-21-99"))

    def test_second_card_preserves_first_but_edit_does_not_transfer_trust(self):
        import pc_binding_v5 as binding
        with tempfile.TemporaryDirectory() as tmp:
            def save(path,data):
                path.write_text(json.dumps(data))
                path.chmod(0o600)
            for name in ("owner","second"):
                path=Path(tmp)/("binding-"+unlock._digest(name)+".json")
                save(path,dict(identity=path.stem,version=1,account=unlock._digest(name),revision="before"))
            binding.carry_unchanged(tmp,"before","after",["owner"],save)
            check=lambda name:json.loads((Path(tmp)/("binding-"+unlock._digest(name)+".json")).read_text())["revision"]
            self.assertEqual(check("owner"),"after")
            self.assertEqual(check("second"),"before")

    def test_signed_observation_does_not_claim_provider_readiness(self):
        state = console()
        self.assertEqual(state["console_state"],"logon")
        self.assertNotIn("provider_ready",state)
        state = observer.parse(proof(state="unlocked", account_sid="S-1-5-21-99",
                                     no_user_token=False,unique_login_sid=""),10000)
        self.assertEqual(state["console_state"], "unlocked")

    def test_reject_ambiguous_stale_or_invalid(self):
        for change in (dict(session_id=True),dict(observed_at_ms=7999),dict(observed_at_ms=11001),
                       dict(version=True),dict(verified=False),dict(state="unlocked"),
                       dict(hid_used=True),dict(account_sid="S-1-5-99"),dict(session_id=0),
                       dict(provider_ready=True),dict(unique_login_sid="invalid")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                observer.parse(proof(**change), 10000)
        with self.assertRaises(ValueError):
            observer.parse(proof()[:-1]+b',"verified":true}', 10000)

    def test_offline_never_falls_back_to_picture(self):
        with patch.object(observer, "_verified_program", side_effect=OSError), \
             patch.object(unlock, "_native_capture", side_effect=AssertionError), \
             patch.object(unlock, "available_profiles",return_value=["a"*32]), \
             tempfile.TemporaryDirectory() as tmp:
            info=unlock.status(root=tmp)
            self.assertFalse(info["verified"])
            self.assertFalse(info["unlock_available"])
            self.assertEqual(info["code"],"console_state_unverified")

    def test_unbound_no_cards_opened_and_profile_validated(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(unlock,"observe",side_effect=console), \
             patch.object(unlock,"available_profiles",return_value=["a"*32]), \
             patch.object(unlock.CardVault,"open",side_effect=AssertionError):
            info=unlock.status(root=tmp)
            self.assertEqual(info["console_state"],"logon")
            self.assertTrue(info["verified"])
            self.assertFalse(info["unlock_available"])
            self.assertEqual(info["code"],"profile_binding_required")
            self.assertNotIn("S-1-", str(info))
            self.assertNotIn("test-controller",str(info))
            other=unlock.status({"profile_id":"b"*32}, root=tmp)
            self.assertFalse(other["provisioned"])
            self.assertEqual(other["code"],"profile_not_found")
            request={"instance":info["instance"],"sequence":1,"profile_id":"default"}
            blocked=unlock.broker_unlock(request,root=tmp)
            self.assertEqual(blocked["code"],"profile_binding_required")
            self.assertEqual(blocked["profile_id"],"a"*32)

    def test_monitor_continuity_is_opaque(self):
        state = dict(console(), console_state="unlocked")
        with tempfile.TemporaryDirectory() as tmp, patch.object(unlock,"observe",return_value=state):
            first = unlock.status(root=tmp)
            self.assertEqual(first["console_account_sid"],unlock.status(root=tmp)["console_account_sid"])
            self.assertNotIn("S-1-", str(first))
            state["console_session_id"] += 1
            self.assertNotEqual(first["console_session_id"],unlock.status(root=tmp)["console_session_id"])

    def test_wake_has_no_buttons(self):
        import types
        from contextlib import nullcontext
        reports=[]
        stub=types.SimpleNamespace(LOCK=nullcontext(), mouse=nullcontext,
            report=lambda _,data:reports.append(data),neutral=lambda *_:None)
        with patch.dict(sys.modules,{"nanokvm_hid":stub}),patch.object(unlock.time,"sleep"):
            unlock._hid_wake()
        self.assertEqual([x[0] for x in reports],[0,0])
        self.assertEqual(sum(r[1] for r in reports)%256,0)


class EngineTests(LocalTempStorage):
    def test_blink_requires_a_fresh_matching_frame(self):
        parts={key:Image.new("L",(310,53),30) for key in ("input","label","prompt","recovery")}
        for im in parts.values():
            ImageDraw.Draw(im).rectangle((21,16,92,32),fill=220)
        reference=panel.empty_panel(parts)
        blinking=dict(parts,input=parts["input"].copy())
        ImageDraw.Draw(blinking["input"]).line((17,16,17,34),fill=255,width=1)
        def check(value):
            panel.compare_empty(reference,panel.empty_panel(value,reference))
        with self.assertRaisesRegex(Refuse,"caret_transition"):
            check(blinking)
        frames=iter([blinking,parts])
        self.assertIs(panel.steady(check,blinking,lambda:next(frames),lambda:0,lambda _:None),parts)
        with self.assertRaisesRegex(Refuse,"caret_not_settled"):
            panel.steady(check,blinking,lambda:blinking,lambda:0,lambda _:None)
        wrong=dict(parts,input=parts["input"].copy())
        ImageDraw.Draw(wrong["input"]).rectangle((57,16,75,30),fill=30)
        with self.assertRaisesRegex(Refuse,"changed_input"):
            panel.steady(check,blinking,lambda:wrong,lambda:0,lambda _:None)
        reference=panel.empty_panel(blinking)
        check(blinking)
        with self.assertRaisesRegex(Refuse,"caret_transition"):
            check(parts)
        self.assertIs(panel.steady(check,parts,lambda:blinking,lambda:0,lambda _:None),blinking)
        with self.assertRaisesRegex(Refuse,"changed_input"):
            check(wrong)

    def test_full_mock_path_one_wake_one_space_one_action_then_signed_readback(self):
        state=console()
        calls=[]
        with tempfile.TemporaryDirectory() as tmp:
            host="a"*32
            book=unlock.CardVault(host,tmp)
            book.open()
            book.save([{"login":"owner","password":"testing"}])
            record={"account":unlock._digest("owner"),"revision":unlock._card_revision(tmp,host)}
            book.close()
            def submit(_):
                calls.append("submit")
                state.update(console_state="unlocked")
            def snap(_):
                nonlocal serial
                serial+=1
                return Sample("s",serial,str(serial),serial/60.,image)
            image=Image.new("RGB",(854,480),"#303030")
            serial=0
            with patch.object(unlock,"_require_binding",return_value=record), \
                 patch.object(unlock,"_capture_sample",side_effect=snap), \
                 patch.object(unlock,"_label_process") as prepared, \
                 patch.object(unlock,"_read_label",return_value="owner") as reader, \
                 patch.object(unlock,"quiet_dark",side_effect=[True,True,True,False,False]), \
                 patch.object(unlock,"clock_shape",return_value="clock"), \
                 patch.object(unlock,"confirm_clock",return_value=("00:00","clock")), \
                 patch.object(unlock.Engine,"check_panel",side_effect=["first","second","third"]) as checks:
                engine=unlock.Engine("default",lambda:state,None,root=tmp,delay=lambda _:None,clock=lambda:serial/60.,
                    wake=lambda:calls.append("wake"),space=lambda:calls.append("space"),
                    type_password=submit)
                result=engine.run()
            reader.assert_called_once_with("first",reader=prepared.return_value.__enter__.return_value)
            prepared.return_value.__exit__.assert_called_once()
            self.assertEqual(checks.call_count,3)
            self.assertEqual(set(engine.phase_ms),{"clockOcrMs","spaceToPanelMs","labelMs","recheckMs","spaceToReadyMs"})
            self.assertEqual(calls,["wake","space","submit"])
            self.assertEqual(result["code"],"verified_unlocked")
            self.assertNotIn("testing",str(result))

    def test_unverified_result_is_never_success(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(unlock,"available_profiles",return_value=["a"*32]), \
             patch.object(unlock.Engine,"run",return_value={"state":"unlocked","code":"pending"}):
            instance=unlock._read_state(tmp)["instance"]
            result=unlock.broker_unlock({"instance":instance,"profile_id":"default","sequence":1},root=tmp)
            self.assertFalse(result["verified"])
            self.assertEqual(result["state"],"failed")

    def test_post_input_uncertainty_is_not_replayed(self):
        def action(engine):
            engine.input_started=True
            raise Refuse("console_identity_changed")
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(unlock,"available_profiles",return_value=["a"*32]), \
             patch.object(unlock.Engine,"run",autospec=True,side_effect=action) as call:
            instance=unlock._read_state(tmp)["instance"]
            req={"instance":instance,"profile_id":"default","sequence":1}
            result=unlock.broker_unlock(req,root=tmp)
            self.assertEqual(result["state"],"uncertain")
            self.assertEqual(result,unlock.broker_unlock(req,root=tmp))
            self.assertEqual(call.call_count,1)

    def test_console_identity_changes_are_rejected(self):
        for name,value in (("target_id","other"),("console_account_sid","S-1-5-22"),
                           ("console_session_id",4),("verified",False),("agent_online",False),
                           ("console_source","local_hdmi"),("console_account_sid","")):
            state = console()
            e=unlock.Engine("default",lambda state=state:state,None)
            e.locked_state()
            state[name]=value
            with self.subTest(name=name), self.assertRaises(Refuse):
                e.locked_state()

    def test_replayed_frame_and_geometry_change(self):
        im=Image.new("RGB",(854,480))
        for second in (Sample("s",2,"a",2,im), Sample("new",2,"b",2,im),
                       Sample("s",1,"b",2,im),Sample("s",2,"b",2,Image.new("RGB",(1024,768)))):
            e=unlock.Engine("default",console,None)
            with patch.object(unlock,"_capture_sample",side_effect=[Sample("s",1,"a",1,im),second]):
                e.frame()
                with self.assertRaises(Refuse):
                    e.frame()

    def test_focus_is_hue_independent_and_ambiguous_lines_are_rejected(self):
        for color in ("#d67c32","#2982bb","#efefef"):
            im=Image.new("RGB",(1280,720),"#202020")
            d=ImageDraw.Draw(im)
            with self.assertRaises(Refuse):
                panel.field(im)
            d.rectangle((540,475,739,476),fill=color)
            self.assertAlmostEqual(panel.field(im)[1],477,delta=1)
            d.rectangle((540,515,739,516),fill=color)
            with self.assertRaises(Refuse):
                panel.field(im)

    def test_reject_nonempty_or_changed_prompt(self):
        parts={key:Image.new("L",(300,54),30) for key in ("input","label","prompt","recovery")}
        for im in parts.values():
            ImageDraw.Draw(im).rectangle((21,16,92,32),fill=220)
        expected=panel.empty_panel(parts)
        panel.compare_empty(expected, panel.empty_panel(parts))
        ImageDraw.Draw(parts["recovery"]).rectangle((95,12,120,33),fill=222)
        with self.assertRaisesRegex(Refuse,"changed_recovery"):
            panel.compare_empty(expected,panel.empty_panel(parts))
        ImageDraw.Draw(parts["input"]).rectangle((214,13,227,35),fill=222)
        with self.assertRaisesRegex(Refuse,"empty_prompt"):
            panel.empty_panel(parts)

    def test_bound_identity_and_revision_are_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            host="a"*32
            state=console()
            vault=unlock.CardVault(host, tmp)
            vault.open()
            vault.save([])
            path=unlock._binding_key(tmp,host,state)
            row=dict(version=1,identity=path.stem,revision=unlock._card_revision(tmp,host),
                     geometry=[1920,1080,800,700,1100],account="fake",controls={
                         k:"" for k in ("input","prompt","recovery","label")})
            path.write_text(json.dumps(row))
            path.chmod(0o600)
            self.assertEqual(unlock._require_binding(tmp,host,state),row)
            with self.assertRaisesRegex(Refuse,"binding_required"):
                unlock._require_binding(tmp,host,dict(state,target_id="other"))
            vault.save([])
            with self.assertRaisesRegex(Refuse,"card_changed"):
                unlock._require_binding(tmp,host,state)

    def test_changed_console_during_ocr_prevents_any_card_open(self):
        state=console()
        time0=time.monotonic()
        frames=iter([Sample("s",i,str(i),time0+i*.00001,Image.new("RGB",(854,480),"#303030"))
                     for i in range(1,4)])
        def read(im, *, reader=None):
            self.assertIsNone(reader)
            state["console_state"]="unlocked"
            return "owner"
        with patch.object(unlock,"resolve_profile",return_value="a"*32), \
             patch.object(unlock,"_require_binding",return_value={"account":unlock._digest("owner")}), \
             patch.object(unlock,"_capture_sample",side_effect=lambda _:next(frames)), \
             patch.object(unlock,"_read_label",side_effect=read), \
             patch.object(unlock.Engine,"check_panel"), \
             patch.object(unlock,"CardVault",side_effect=AssertionError):
            with self.assertRaisesRegex(Refuse, "console_changed"):
                unlock.Engine("default",lambda:state,None).run()


class WarmClockTests(unittest.TestCase):
    def setUp(self):
        import pc_screen_v5 as screen
        self.screen = screen
        self.slot = screen._ClockSlot()
        for item, name in ((screen,"_clock_process"), (screen.threading,"Timer")):
            p=patch.object(item,name)
            self.addCleanup(p.stop)
            setattr(self,name,p.start())
        self.proc=self._clock_process.return_value
        self.proc.poll.return_value=None

    def test_read_only_warmup_one_use_no_frames(self):
        self.slot.prime()
        self.slot.prime()
        self._clock_process.assert_called_once()
        self.proc.communicate.assert_not_called()
        self.assertIs(self.slot.take(), self.proc)
        self.assertIsNone(self.slot.take())
        self.slot.expire(self.proc)
        self.Timer.return_value.cancel.assert_called_once()
        self.proc.kill.assert_not_called()

    def test_unused_reader_expires(self):
        self.slot.prime()
        self.slot.expire(self.proc)
        self.assertIsNone(self.slot.take())
        self.proc.communicate.assert_not_called()
        self.proc.kill.assert_called_once()
        self.proc.wait.assert_called_once()

    def test_primed_process_failure_preserves_cold_path(self):
        self.Timer.return_value.start.side_effect=RuntimeError()
        self.slot.prime()
        self.proc.kill.assert_called_once()
        self.assertIsNone(self.slot.take())

    def test_clock_timeout_reaped_not_retried(self):
        with patch.object(self.screen,"clock_slot",self.slot):
            self.slot.prime()
            self.proc.communicate.side_effect=unlock.subprocess.TimeoutExpired("ocr",2.2)
            with self.assertRaises(unlock.subprocess.TimeoutExpired):
                self.screen.read_clock(Image.new("L",(110,26),0))
            self._clock_process.assert_called_once()
            self.proc.kill.assert_called_once()
            self.assertIsNone(self.slot.take())

    def test_verified_ready_only(self):
        state=console()
        with tempfile.TemporaryDirectory() as tmp, patch.object(unlock,"CARD_ROOT",tmp), \
             patch.object(unlock,"observe",return_value=state), \
             patch.object(unlock,"_require_binding") as binding, \
             patch.object(unlock,"available_profiles",return_value=["a"*32]), \
             patch.object(unlock,"_native_capture",side_effect=AssertionError), \
             patch.object(unlock,"clock_slot",self.slot):
            binding.side_effect=Refuse("profile_binding_required")
            self.assertFalse(unlock.status(root=tmp)["unlock_available"])
            self._clock_process.assert_not_called()
            binding.side_effect=None
            self.assertTrue(unlock.status(root=tmp)["unlock_available"])
            self._clock_process.assert_called_once()
            self.proc.communicate.assert_not_called()

    def test_hid_mark_only_for_space_after_write(self):
        import types
        from contextlib import nullcontext
        events=[]
        stub=types.SimpleNamespace(LOCK=nullcontext(), endpoint=lambda *_:nullcontext(),
            report=lambda *_:events.append("report"),neutral=lambda *_:events.append("release"))
        with patch.dict(sys.modules,{"nanokvm_hid":stub}),patch.object(unlock.time,"sleep"), \
             patch.object(unlock.time,"monotonic_ns",side_effect=lambda:events.append("mark") or 42):
            self.assertEqual(unlock._hid_keyboard_text(" "),42)
            self.assertEqual(events[:3],["report","mark","release"])
            self.assertIsNone(unlock._hid_keyboard_text(" ",submit=True))
            self.assertEqual(events.count("mark"),1)


class ReaderTests(unittest.TestCase):
    def test_abort_before_checked_crop_closes_empty_reader(self):
        from contextlib import ExitStack
        with patch.object(unlock.subprocess,"Popen") as start, \
             patch.object(unlock,"clock_shape",side_effect=["clock","different"]), \
             patch.object(unlock,"confirm_clock",return_value=("00:00","clock")), \
             patch.object(unlock.Engine,"frame",return_value=object()):
            child=start.return_value
            child.poll.return_value=None
            with self.assertRaisesRegex(Refuse,"clock_changed"), ExitStack() as stack:
                unlock.Engine("default",console,None)._checked_label(object(),stack)
            child.communicate.assert_not_called()
            child.kill.assert_called_once()
            child.wait.assert_called_once()

    def test_reader_timeout_no_restart_and_no_orphan(self):
        with patch.object(unlock.subprocess,"Popen") as start:
            child=start.return_value
            child.poll.return_value=None
            child.communicate.side_effect=unlock.subprocess.TimeoutExpired("ocr",1.6)
            self.assertEqual(unlock._ocr(Image.new("L",(110,26),0)),"")
            start.assert_called_once()
            child.communicate.assert_called_once()
            child.kill.assert_called_once()
            child.wait.assert_called_once()

    def test_reader_failure_never_uses_partial_output(self):
        with patch.object(unlock.subprocess,"Popen") as start:
            child=start.return_value
            child.communicate.return_value=(b"sample",None)
            child.returncode=2
            self.assertEqual(unlock._ocr(Image.new("L",(110,26),0)),"")
            child.kill.assert_not_called()
        with patch.object(unlock.subprocess,"Popen",side_effect=OSError):
            with self.assertRaisesRegex(Refuse,"account_unreadable"):
                unlock._ocr(Image.new("L",(110,26),0))


class BrokerTests(unittest.TestCase):
    def test_only_bounded_pre_input_timings_are_returned_once(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(unlock,"available_profiles",return_value=["a"*32]), \
             patch.object(unlock,"Engine") as mock:
            engine=mock.return_value
            engine.input_started=True
            engine.run.return_value={"state":"unlocked","code":"verified_unlocked"}
            engine.phase_ms={"spaceToPanelMs":120, "labelMs":"bad", "recheckMs":-1,
                             "spaceToReadyMs":99999,"private":"not for the client"}
            instance=unlock._read_state(tmp)["instance"]
            query={"instance":instance, "sequence":1}
            actual=unlock.broker_unlock(dict(query,profile_id="default"), root=tmp)
            self.assertEqual(actual.pop("timing"),{"spaceToPanelMs":120})
            self.assertEqual(actual,unlock.broker_result(query,root=tmp))
            self.assertNotIn("timing",unlock._read_state(tmp)["last"])

    def test_unlock_sequence_is_durable_and_duplicate_does_not_repeat_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            class FakeEngine:
                def __init__(self, profile_id, status, capture, *, root):
                    calls.append((profile_id, status, capture, root))

                def run(self):
                    return {"state": "unlocked", "code": "verified_unlocked",
                            "account_matched": True, "woke_display": False,
                            "dismissed_clock": True}

            with patch.object(unlock, "available_profiles", return_value=["a"*32]), \
                 patch.object(unlock, "Engine", FakeEngine):
                state = unlock._read_state(tmp)
                request = {"instance": state["instance"], "profile_id": "default", "sequence": 1}
                first = unlock.broker_unlock(request, status=lambda: {}, capture=lambda: None, root=tmp)
                duplicate = unlock.broker_unlock(request, status=lambda: {}, capture=lambda: None, root=tmp)
                result = unlock.broker_result({"instance": state["instance"], "sequence": 1}, root=tmp)
            self.assertEqual(len(calls), 1)
            self.assertEqual(first["state"], "succeeded")
            self.assertEqual(duplicate, first)
            self.assertEqual(result, first)
            self.assertEqual(unlock._read_state(tmp)["next_sequence"], 2)

    def test_stale_running_attempt_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = unlock._new_state()
            state["next_sequence"] = 2
            state["active"] = {"sequence": 1, "profile_id": "default", "state": "running",
                                "code": "unlock_in_progress", "started_at": 1,
                                "pid": -1, "boot_id": "0" * 36}
            unlock._write_state(tmp, state)
            result = unlock.broker_result({"instance": state["instance"], "sequence": 1}, root=tmp)
            self.assertEqual(result["state"], "uncertain")
            self.assertEqual(result["code"], "attempt_outcome_uncertain")
            self.assertIsNone(unlock._read_state(tmp)["active"])


if __name__ == "__main__":
    unittest.main()

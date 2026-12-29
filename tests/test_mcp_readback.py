"""Only dummy console readbacks. No input and no authentication."""
import unittest
from unittest.mock import patch,Mock
import sys
if sys.platform=="linux":
    import mcp_extra as m

@unittest.skipUnless(sys.platform=="linux","Linux transport required")
class Readback(unittest.TestCase):
    def setUp(self):
        self.params={"instance":"a"*32,"sequence":5}
        self.done=dict(code="verified_unlocked",verified=True,account_matched=True,state="succeeded")
        self.status=dict(instance="a"*32,next_sequence=6,agent_online=True,console_verified=True,
                         console_state="unlocked",active=False,state="ready",verified=True,
                         code="console_unlocked",private="must-not-leak")
    def test_ok(self):
        with patch.object(m,"power_rpc",return_value=self.status) as rpc:
            m._verified_readback(self.done,self.params,lambda:True)
            rpc.assert_called_once_with("pc_status",{})
        self.assertNotIn("private",self.done["readback"])
        self.assertTrue(self.done["readback"]["verified"])

    def test_no_assumption(self):
        for k,bad in [("console_verified",False),("verified",False),("console_state","locked"),
                      ("active",True),("agent_online",False),("instance","b"*32),("next_sequence",8)]:
            with patch.object(m,"power_rpc",return_value=dict(self.status,**{k:bad})):
                m._verified_readback(self.done,self.params,lambda:True)
                self.assertNotIn("readback",self.done)

    def test_no_access(self):
        with patch.object(m,"power_rpc",return_value=self.status) as rpc:
            m._verified_readback(self.done,self.params,lambda:False)
            m._verified_readback(dict(self.done,account_matched=False),self.params,lambda:True)
            rpc.assert_not_called()
            m._verified_readback(self.done,self.params,Mock(side_effect=[True,False]))
            self.assertNotIn("readback",self.done)
    def test_busy(self):
        with patch.object(m,"power_rpc",side_effect=ValueError("busy")) as rpc:
            m._verified_readback(self.done,self.params,lambda:True)
            self.assertNotIn("readback",self.done)
            rpc.assert_called_once_with("pc_status",{})


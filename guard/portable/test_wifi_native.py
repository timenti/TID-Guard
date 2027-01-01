"""Replay the panel button, service entry points and station using a fake driver."""
import hashlib,stat
from contextlib import ExitStack
from test_r25 import ut,temp,w,wp,u,Mock,patch,NS,C,Path

class DeskGate(ut.TestCase):
    def test_profile_requires_local_screen_and_ignores_any_legacy_permit(self):
        for ready,local in ((True,True),(False,True),(True,False),(False,False)):
            with patch.object(w,'_exists',return_value=True),patch.object(w,'_desk_ready',return_value=ready),\
                 patch.object(w,'_panel_context',return_value=local),patch.object(w,'_usr_permitted') as legacy:
                self.assertEqual(w.permitted(),ready and local)
                legacy.assert_not_called()
    def test_missing_and_partial_installs_never_open_access(self):
        for err in (OSError(),PermissionError(),FileNotFoundError()):
            with patch.object(w,'_exists',return_value=True),patch.object(w,'_desk_ready',side_effect=err):
                self.assertFalse(w.permitted())
        for exists in (True,False):
            with patch.object(w,'_exists',return_value=False),patch.object(w,'_usr_permitted',return_value=exists),\
                 patch.object(w,'_panel_context') as desk:
                self.assertEqual(w.permitted(),exists)
                desk.assert_not_called()

class RememberedNetworks(ut.TestCase):
    def attempt(self,*,kind='WPA2',saved=True,answer=False,vanish=False,success=False,enabled=True):
        network=w.Network(b'Test Lab',3,kind)
        radio=Mock()
        radio.enabled.return_value=True
        radio.current.return_value=(b'',{})
        old={b'9':(network.raw,enabled)} if saved else {}
        radio.profiles.side_effect=[old,{} if vanish else old,old,old,old,old]
        radio.scan.return_value=[network]
        radio.join.side_effect=None if success else w.Unavailable()
        live=Mock()
        steps=[('join',network),'back']
        with ExitStack() as st:
            st.enter_context(patch.object(wp,'permitted',return_value=True))
            st.enter_context(patch.object(wp,'ScanFeed',return_value=Mock()))
            st.enter_context(patch.object(wp,'choose_row',side_effect=steps))
            st.enter_context(patch.object(wp,'progress',side_effect=lambda *v:v[-1]()))
            st.enter_context(patch.object(wp,'wifi_reconnect'))
            st.enter_context(patch.object(wp,'site'))
            st.enter_context(patch.object(wp,'lcd_route'))
            edit=st.enter_context(patch.object(wp,'edit',return_value=None))
            confirm=st.enter_context(patch.object(wp,'confirm',return_value=answer))
            wp._networks(None,None,None,Mock(),radio,live)
        radio.forget.assert_not_called()
        radio.pin.assert_not_called()
        return radio,edit,confirm
    def test_unavailable_is_not_a_credential_failure(self):
        for kind in ('WPA2','WPA3'):
            for enabled in (True,False):
                radio,edit,confirm=self.attempt(kind=kind,enabled=enabled)
                edit.assert_not_called()
                confirm.assert_called_once()
                self.assertEqual(radio.join.call_args.args[1],None)
    def test_manual_replacement_cancel_keeps_profile(self):
        radio,edit,confirm=self.attempt(answer=True)
        confirm.assert_called_once()
        edit.assert_called_once()
        radio.join.assert_called_once()
        self.assertIsNone(radio.join.call_args.args[1])
    def test_temporarily_empty_list_does_not_prompt(self):
        radio,edit,confirm=self.attempt(vanish=True)
        radio.join.assert_not_called()
        confirm.assert_not_called()
        edit.assert_not_called()
    def test_known_network_can_connect_without_input(self):
        radio,edit,confirm=self.attempt(success=True)
        radio.join.assert_called_once()
        edit.assert_not_called()
        confirm.assert_not_called()
    def test_ip_timeout_does_not_replace_credentials(self):
        for kind in ('WPA2','WPA3'):
            for replacement in (False,True):
                radio=w.Wifi()
                n=w.Network(b'Test Lab',3,kind)
                with ExitStack() as st:
                    prev=b'WIFI_CFG_SSID=Old\n'
                    auto=st.enter_context(patch.object(w,'AUTO'))
                    auto.read_bytes.return_value=prev
                    st.enter_context(patch.object(w,'MARK')).exists.return_value=False
                    st.enter_context(patch.object(w,'permitted',return_value=True))
                    st.enter_context(patch.object(w,'lease'))
                    st.enter_context(patch.object(radio,'state',return_value={b'id':b'2'}))
                    st.enter_context(patch.object(radio,'profiles',return_value={b'2':(b'Old',True),b'9':(n.raw,False)}))
                    st.enter_context(patch.object(radio,'wait',side_effect=[True,False,True]))
                    st.enter_context(patch.object(radio,'ask',return_value=b'11'))
                    commands=st.enter_context(patch.object(radio,'ok'))
                    pin=st.enter_context(patch.object(radio,'pin'))
                    with self.assertRaises(w.Unavailable):
                        radio.join(n,'test-profile-only' if replacement else None)
                    pin.assert_not_called()
                    sent=[call.args[0] for call in commands.call_args_list]
                    self.assertNotIn(b'SAVE_CONFIG',sent)
                    self.assertEqual([cmd for cmd in sent if cmd.startswith(b'REMOVE_NETWORK')],[b'REMOVE_NETWORK 11'] if replacement else [])
                    self.assertIn(b'SELECT_NETWORK 2',sent)
                    self.assertFalse(any(cmd.startswith(b'SET_NETWORK 9 ') for cmd in sent))

    def test_unknown_network_asks_once(self):
        radio,edit,confirm=self.attempt(saved=False)
        radio.join.assert_not_called()
        edit.assert_called_once()
        confirm.assert_not_called()

class Station(ut.TestCase):
    def setUp(self):
        self.assertEqual(Path(w.__file__),C/'panel/wifi_link.py')
        self.root=temp(self)
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.flag=self.root/'net/wlan0/flags'
        self.flag.parent.mkdir(parents=True)
        self.flag.write_bytes(b'0x1002\n')
        self.sock=Mock()
        self.sock.is_socket.return_value=False
        self.ap=Mock()
        self.ap.is_socket.return_value=False
        self.vendor=Mock()
        self.vendor.read_bytes.return_value=b'fixture'
        self.vendor.lstat.return_value=NS(st_uid=0,st_mode=stat.S_IFREG|0o755,st_size=7)
        self.vendor.__str__=Mock(return_value='/kvmcomm/scripts/wifi.sh')
        self.allowed=True
        self.permit=lambda:self.allowed
        self.calls=[]
        self.requests=[]
        self.profiles={}
        self.status=b'INACTIVE'
        self.radio=w.Wifi()
        self.lease=Mock()
        for key,value in dict(RADIOS=self.root/'net',MARK=self.root/'mark',AUTO=self.root/'wifi.conf',
                AP=self.ap,SOCK=self.sock,VENDOR=self.vendor,VENDOR_SHA=hashlib.sha256(b'fixture').hexdigest(),
                permitted=self.permit,run=self.run_cmd,lease=self.lease).items():
            stack.enter_context(patch.object(w,key,value))
        stack.enter_context(patch.object(w.Wifi,'ask',side_effect=self.ask))
        stack.enter_context(patch.object(wp,'permitted',self.permit))
        stack.enter_context(patch.object(wp,'MARK',w.MARK))
        stack.enter_context(patch.object(w.time,'sleep'))
    def ask(self,command):
        self.requests.append(command)
        if not self.allowed or not self.sock.is_socket():raise w.Unavailable()
        if command==b'PING':return b'PONG'
        if command==b'STATUS':
            more=b'\nid=2\nssid=Phone\nip_address=192.0.2.1' if self.status==b'COMPLETED' else b''
            return b'wpa_state='+self.status+more
        if command==b'LIST_NETWORKS':
            return b'network id / ssid / bssid / flags\n'+b'\n'.join(
                k+b'\t'+ssid+b'\tany\t'+(b'' if on else b'[DISABLED]') for k,(ssid,on) in self.profiles.items())
        if command==b'SCAN_RESULTS':return b'00:00:00:00:00:00\t2437\t-63\t[WPA2-PSK][ESS]\tPhone'
        if command.startswith(b'ENABLE_NETWORK '):
            i=command.split()[1]
            self.profiles[i]=(self.profiles[i][0],True)
        elif command not in (b'SCAN',b'RECONNECT',b'SAVE_CONFIG'):raise AssertionError(command)
        return b'OK'
    def run_cmd(self,cmd,limit):
        self.calls.append(tuple(cmd))
        if not self.allowed:raise w.Unavailable()
        if cmd[0]==w.CONTROL:
            if cmd[2:]==['start','tid-wifi-off.service']:return w.native_switch('off')
            self.assertEqual(cmd[2:],['reload-or-restart','tid-wifi-on.service'])
            return w.native_switch('on')
        if cmd[0]==w.IP:
            self.assertEqual(cmd[1:-1],['link','set','dev','wlan0'])
            self.flag.write_bytes(b'0x1003' if cmd[-1]=='up' else b'0x1002')
        elif cmd==[str(w.VENDOR),'try_scan']:
            self.sock.is_socket.return_value=True
            self.status=b'INACTIVE'
        elif cmd==[str(w.VENDOR),'connect_stop']:
            if self.status==b'COMPLETED':self.profiles[b'2']=(b'Phone',False)
            self.status=b'DISCONNECTED'
            w.AUTO.unlink(missing_ok=True)
        else:raise AssertionError(cmd)
    def test_desk_service_selects_stock_radio_and_retains_networks(self):
        actions=[]
        def local(cmd,limit):
            if cmd[0]==w.CONTROL:
                actions.append(cmd[2:])
                if cmd[2:]==['start','tid-desk-wifi-off.service']:return w.native_switch('off')
                self.assertEqual(cmd[2:],['reload-or-restart','tid-desk-wifi-on.service'])
                return w.native_switch('on')
            return self.run_cmd(cmd,limit)
        with patch.object(w,'desk_station',return_value=True),patch.object(w,'run',local),\
             patch.object(w,'DESK_VENDOR_SHA',w.VENDOR_SHA),patch.object(w,'VENDOR_SHA','0'*64):
            self.radio.power(True)
            self.assertTrue(self.radio.enabled())
            self.assertEqual(self.radio.scan()[0].raw,b'Phone')
            self.profiles={b'2':(b'Phone',True),b'7':(b'Spare',False)}
            self.radio.power(False)
            self.assertFalse(self.radio.enabled())
            self.assertEqual(len(self.profiles),2)
            self.assertEqual(len(actions),2)
            self.vendor.read_bytes.return_value=b'wrong firmware'
            with self.assertRaises(w.Unavailable):self.radio.power(True)
        with patch.object(w,'desk_station',return_value=False),patch.object(w,'DESK_VENDOR_SHA',w.VENDOR_SHA),\
             patch.object(w,'VENDOR_SHA','0'*64):
            self.vendor.read_bytes.return_value=b'fixture'
            with self.assertRaises(w.Unavailable):self.radio.power(True)

    def test_idle_without_socket_has_switch_no_actions(self):
        self.assertEqual(self.radio.home(),('Выключен',-1))
        self.assertEqual(self.radio.scan(),[])
        self.assertFalse(self.calls or self.requests)
    def test_start_then_scan_without_password_or_profile(self):
        self.radio.power(True)
        self.assertTrue(self.radio.enabled())
        self.assertEqual(self.radio.scan()[0].raw,b'Phone')
        self.assertIn((w.IP,'link','set','dev','wlan0','up'),self.calls)
        self.assertNotIn(b'SAVE_CONFIG',self.requests)
        self.lease.assert_not_called()
    def test_toggle_cycle_keeps_existing_profiles(self):
        self.radio.power(True)
        self.profiles={b'2':(b'Phone',True),b'7':(b'Spare',False)}
        self.radio.pin(b'Phone')
        self.status=b'COMPLETED'
        self.radio.power(False)
        self.assertEqual(len(self.profiles),2)
        self.assertFalse(w.interface_up() or self.radio.enabled())
        self.assertIn((w.IP,'link','set','dev','wlan0','down'),self.calls)
        self.assertTrue(w.MARK.is_file())
        self.radio.power(True)
        self.assertTrue(self.radio.auto(b'Phone'))
        self.assertFalse(w.MARK.exists())
        self.assertTrue(self.profiles[b'2'][1])
        self.assertFalse(self.profiles[b'7'][1])
        self.lease.assert_called_once_with()
        self.assertNotIn('Phone',str(self.calls))
    def test_changed_profile_not_reenabled(self):
        self.radio.power(True)
        self.profiles={b'2':(b'Phone',True)}
        self.radio.pin(b'Phone')
        self.status=b'COMPLETED'
        self.radio.power(False)
        self.profiles[b'2']=(b'Office',False)
        self.radio.power(True)
        self.assertNotIn(b'ENABLE_NETWORK 2',self.requests)
        self.assertFalse(w.AUTO.exists())
    def test_refuse_unknown_commands_and_usr(self):
        for arg in ('reset','ap_stop','try_connect',None):
            with self.assertRaises(w.Unavailable):w.native_switch(arg)
        self.allowed=False
        for on in (True,False):
            with self.assertRaises(w.Unavailable):self.radio.power(on)
        self.assertFalse(self.calls)
    def test_no_touching_active_hotspot_or_second_device(self):
        self.ap.is_socket.return_value=True
        with self.assertRaises(w.AccessPointBusy):self.radio.power(True)
        self.ap.is_socket.return_value=False
        (self.root/'net/wlan1').mkdir()
        with self.assertRaises(w.Unavailable):self.radio.power(False)
        self.assertFalse(self.calls)
    def test_changed_vendor_never_run(self):
        self.vendor.read_bytes.return_value=b'changed'
        with self.assertRaises(w.Unavailable):w.native_switch('on')
        self.assertFalse(self.calls)
    def test_no_false_success_for_skipped_unit(self):
        with patch.object(w,'run'):
            with self.assertRaises(w.Unavailable):self.radio.power(True)
            self.flag.write_bytes(b'0x1003')
            with self.assertRaises(w.Unavailable):self.radio.power(False)
        self.assertFalse(w.MARK.exists())
    def test_no_false_success_if_down_ignored(self):
        self.radio.power(True)
        def faulty(cmd,limit):
            if cmd[0]!=w.IP:return self.run_cmd(cmd,limit)
        with patch.object(w,'run',side_effect=faulty):
            with self.assertRaises(w.Unavailable):self.radio.power(False)
        self.assertFalse(w.MARK.exists())
    def test_missing_service_rolls_back_only_our_transition(self):
        def faulty(cmd,limit):
            if cmd[-1]=='try_scan':raise w.Unavailable()
            return self.run_cmd(cmd,limit)
        for flag in (b'0x1002',b'0x1003'):
            self.flag.write_bytes(flag)
            with patch.object(w,'run',side_effect=faulty):
                with self.assertRaises(w.Unavailable):self.radio.power(True)
            self.assertEqual(self.flag.read_bytes(),flag)
    def test_usr_during_start_stops_followup(self):
        def interrupt(cmd,limit):
            result=self.run_cmd(cmd,limit)
            if cmd[-1]=='try_scan':self.allowed=False
            return result
        with patch.object(w,'run',side_effect=interrupt):
            with self.assertRaises(w.Unavailable):self.radio.power(True)
        self.assertNotIn(b'RECONNECT',self.requests)
        self.lease.assert_not_called()
    def test_actual_button_in_menu(self):
        self.menu(['power','back'])
        self.assertTrue(self.radio.enabled())
        self.assertIn(b'SCAN',self.requests)
        self.menu(['power','back'],confirmed=False)
        self.assertTrue(w.interface_up())
        self.menu(['power','back'],confirmed=True)
        self.assertFalse(w.interface_up())
    def menu(self,actions,confirmed=False):
        draws=[]
        def choose(*args,**kwargs):
            im,buttons=kwargs['painter'](u,'Wi-Fi',args[5],0,None,'',None,False)
            self.assertEqual(im.size,(320,172))
            draws.append([k for k,_ in buttons])
            action=actions.pop(0)
            if action!='refresh':self.assertIn(action,draws[-1])
            return action
        with patch.object(wp,'choose_row',side_effect=choose),patch.object(wp,'confirm',return_value=confirmed),\
                patch.object(wp,'progress',side_effect=lambda *v:v[-1]()),patch.object(wp.wifi_reconnect,'cancel'),\
                patch.object(wp.site,'changed'),patch.object(wp.lcd_route,'changed'):
            wp._networks(None,None,None,u,self.radio,Mock())
        return draws
    def test_timeouts_recover_without_closing_settings(self):
        self.radio.power(True)
        with patch.object(self.radio,'profiles',side_effect=[TimeoutError(),{}]):
            draws=self.menu(['retry','back'])
        self.assertNotIn('retry',draws[-1])
        with patch.object(self.radio,'results',side_effect=[[],TimeoutError()]):
            self.assertIn('retry',self.menu(['refresh','back'])[-1])
        with patch.object(self.radio,'state',side_effect=TimeoutError()):
            self.assertEqual(self.menu(['back'])[0],['back','retry'])
    def test_no_new_management_in_vpn(self):
        reader=(C/'lib/radio.py').read_text('utf8')
        for word in ('native_switch','def power','systemctl','try_scan','connect_stop','RECONNECT'):
            self.assertNotIn(word,reader)
        for verb in ('on','off'):
            unit=(C/'units'/('tid-wifi-'+verb+'.service')).read_text('utf8')
            self.assertIn('ConditionPathExists=/run/tid-usr/permit',unit)
            self.assertIn('ExecCondition=/usr/bin/systemctl is-active --quiet tid-panel.service',unit)
            self.assertNotIn('Requisite=',unit)
            self.assertIn('ProtectSystem=strict\nPrivateTmp=yes\n',unit)
            self.assertNotIn(' /tmp',unit)
            self.assertIn('ExecStart=/usr/local/bin/python3 -IB /userapp/TID/wifi_link.py '+verb+'\n',unit)
            self.assertNotIn('[Install]',unit)
            self.assertNotIn('reset',unit)

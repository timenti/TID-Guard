"""Portable contract checks. Uses the real sequence method with all I/O replaced."""
import ast,base64,io,json,re,sys,time,unittest,threading,contextlib
from unittest.mock import Mock
from pathlib import Path
from types import SimpleNamespace
from PIL import Image
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'server'))
import monitor_view

class WindowsShortcuts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source=(root/'server/mcp_extra.py').read_text('utf8')
        tree=ast.parse(source)
        handler=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='MCPHandler')
        method=next(n for n in handler.body if getattr(n,'name',None)=='key_sequence')
        cls.defs=compile(ast.Module(body=[method],type_ignores=[]),'key_sequence','exec')
        cls.notices=compile(source[source.index('LCD_ACTIONS ='):source.index('class MCPHandler')],'lcd','exec')
        cls.entries=json.loads((root/'docs/windows-shortcuts.json').read_text('utf8'))

    def setUp(self):
        self.sender=Mock()
        sock=Mock()
        sock.socket.return_value=contextlib.nullcontext(self.sender)
        self.state=dict(mode=2,rotation=0,revision='a'*32)
        self.host=dict(console_verified=True,console_state='unlocked',console_account_sid='private',console_session_id='A')
        self.env=dict(re=re,monitor_view=monitor_view,DESKTOP_LOCK=threading.Lock(),
                      nanokvm_control=SimpleNamespace(desktop_activity=contextlib.nullcontext),
                      power_rpc=Mock(return_value=self.host),monitor_call=Mock(return_value=self.state),
                      socket=sock,time=SimpleNamespace(monotonic=time.monotonic,sleep=lambda _:None),json=json)
        exec(self.defs,self.env)
        exec(self.notices,self.env)
        self.view=dict(monitor=2,revision='a'*32,focus_verified=True,settleMs=0)
        self.rect=dict(left=20,top=10,width=56,height=20,sourceWidth=320,sourceHeight=172)
        self.ctx=dict(self.view,region=self.rect)
        buf=io.BytesIO()
        Image.new('RGB',(320,172),'white').save(buf,'JPEG')
        self.shot=dict(structuredContent=dict(ok=True,width=320,height=172,captureId='capture'),
                       content=[dict(type='image',mimeType='image/jpeg',data=base64.b64encode(buf.getvalue()).decode())])
        self.h=Mock()
        self.h.live_frame.return_value=self.shot
        self.h.native_action.return_value={'structuredContent':{'ok':True}}
        self.h.native_authorized.return_value=True
        self.steps=[dict(keys=['ControlLeft','KeyC']),dict(keys=['ControlLeft','KeyV'])]

    def run_seq(self,**overrides):
        args=dict(steps=self.steps,focus_verified=True,visual=self.ctx)
        args.update(overrides)
        return self.env['key_sequence'](self.h,args)

    def test_shortcut_catalogue(self):
        self.assertEqual(len(self.entries),len({entry['id'] for entry in self.entries}))
        for entry in self.entries:
            self.h.native_action.reset_mock()
            args=entry['arguments']
            result=self.run_seq(steps=[args],visual=self.view)
            self.assertTrue(result['structuredContent']['screenshot_ok'])
            self.h.native_action.assert_called_once_with('press_keys',dict(args,holdMs=50))

    def test_crop_only(self):
        reply=self.run_seq()
        info=reply['structuredContent']
        self.assertEqual(info['shortcuts_completed'],2)
        self.assertTrue(info['screenshot_ok'])
        self.assertEqual(info['frame']['sourceWidth'],320)
        self.assertEqual(info['frame']['captureId'],'capture')
        self.assertNotIn('private',json.dumps(reply))
        self.assertNotIn('KeyC',json.dumps(reply))
        self.assertEqual(reply['content'][1]['mimeType'],'image/png')
        with Image.open(io.BytesIO(base64.b64decode(reply['content'][1]['data']))) as im:self.assertEqual(im.size,(56,20))
        self.h.live_frame.assert_called_once()

    def test_expired_before_second_step(self):
        for what in ('session','monitor','rights'):
            self.setUp()
            if what=='session':self.env['power_rpc'].side_effect=[self.host,dict(self.host,console_session_id='B')]
            if what=='monitor':self.env['monitor_call'].side_effect=[self.state,dict(self.state,mode=1)]
            if what=='rights':self.h.native_authorized.side_effect=[True,False]
            with self.assertRaises(ValueError):self.run_seq()
            self.h.native_action.assert_called_once()
            self.h.live_frame.assert_not_called()

    def test_invalid_args_before_input(self):
        for bad in (dict(self.ctx,region=dict(self.rect,left=290)),dict(self.ctx,monitor=1),
                    dict(self.ctx,focus_verified=False),dict(self.ctx,region={'keys':True}),
                    dict(self.ctx,revision='b'*32),dict(self.ctx,tiles=[])):
            with self.assertRaises(ValueError):self.run_seq(visual=bad)
        with self.assertRaises(ValueError):self.run_seq(focus_verified=False)
        self.h.native_action.assert_not_called()

    def test_after_capture_does_not_expose_full_image_or_repeat(self):
        for error in ('geometry','rights','session','damaged'):
            self.setUp()
            if error=='geometry':self.shot['structuredContent']['width']=318
            if error=='rights':self.h.native_authorized.side_effect=[True,True,True,False]
            if error=='session':self.env['power_rpc'].side_effect=[self.host]*3+[dict(self.host,console_session_id='B')]
            if error=='damaged':self.shot['content'][0]['data']='xxxx'
            reply=self.run_seq()
            self.assertFalse(reply['structuredContent']['screenshot_ok'])
            self.assertNotIn('frame',reply['structuredContent'])
            self.assertEqual(self.h.native_action.call_count,2)
            self.assertEqual([x['type'] for x in reply['content']],['text'])

    def test_display_filters(self):
        for k,code in [('C','copy'),('X','cut'),('A','select_all'),('V','paste'),('Z','undo'),('Y','redo'),('F','find'),('S','save')]:
            for ctrl in ('ControlLeft','ControlRight'):
                arg={'keys':['Key'+k,ctrl]}
                self.assertEqual(self.env['lcd_shortcut']('press_keys',arg),code)
                self.assertEqual(self.env['lcd_shortcut']('hid_key_sequence',dict(steps=[arg])),code)
        self.assertEqual(self.env['lcd_shortcut']('hid_key_sequence',dict(steps=self.steps)),'sequence')
        self.assertEqual(self.env['lcd_shortcut']('press_keys',dict(keys=['AltLeft','Tab'])),'shortcut')
        for args in (dict(text='secret'),dict(keys=['KeyC']),dict(keys=['ShiftLeft','KeyA']),None):
            self.assertIsNone(self.env['lcd_shortcut']('press_keys',args))
        for status,result,gesture,expected in [(200,{},'undo','undo'),(200,{'isError':True},'copy','deny'),
                                               (200,{},'secret','keys'),(403,{},'copy',None)]:
            self.sender.reset_mock()
            self.env['lcd_notify']('press_keys',status,{'result':result},gesture)
            if expected is None:self.sender.sendto.assert_not_called()
            else:self.assertEqual(self.sender.sendto.call_args.args[0].split(b':')[0].decode(),expected)


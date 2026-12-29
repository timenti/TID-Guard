"""Isolated image-transport contract. No desktop, real input or network."""
import base64
import io
import json
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import monitor_view as view


class Region(unittest.TestCase):
    def setUp(self):
        im=Image.new("RGB",(192,108),"red")
        im.paste("blue",(10,20,40,48))
        buf=io.BytesIO()
        im.save(buf,format="JPEG",quality=65)
        self.jpeg=buf.getvalue()
        self.image={"type":"image","mimeType":"image/jpeg","data":base64.b64encode(self.jpeg).decode()}
        self.area=dict(left=5,top=10,width=67,height=46,sourceWidth=192,sourceHeight=108)
        self.revision="a"*32
        self.meta=dict(ok=True,width=192,height=108,captureId="live")
        self.get=Mock(return_value=view._image_result(self.meta,self.image))
        self.state=dict(mode=2,reason="mirrored",rotation=0,revision=self.revision)
        self.call=Mock(return_value=self.state)
        self.native=Mock(return_value={"structuredContent":{"ok":True}})
        self.console=Mock(return_value={"verified":True,"console_state":"unlocked","console_session_id":"A"})
        self.ctx=dict(monitor=2,revision=self.revision,focus_verified=True,settleMs=0)

    def act(self,**params):
        return view.visual_step(self.call,self.console,self.native,self.get,nullcontext,Mock(),
                                "press_keys",dict(keys=["Escape"],visual=dict(self.ctx,**params)))

    def test_settle(self):
        def read(i):
            return view._image_result(dict(self.meta,captureId=str(i)),self.image)
        for levels, count in [([1,1],2),([1,2,3,3],4),([1,2,3,4,5],5)]:
            now=[0.0]
            self.get.side_effect=[read(i) for i in range(len(levels))]
            def wait(n,now=now):
                now[0]+=n
            with patch.object(view,"_region_grid",side_effect=[bytes([v*20])*640 for v in levels]):
                shot,n=view._region_capture(self.get,self.area,lambda:True,0.4,
                                            lambda now=now:now[0],wait)
            self.assertEqual((shot["structuredContent"]["captureId"],n),(str(count-1),count))
            self.assertAlmostEqual(now[0],0.4)

    def test_settle_real_images(self):
        a,b=[view._image_result(dict(self.meta,captureId=c),self.image) for c in ("a","b")]
        self.get.side_effect=[a,b]
        with patch.object(view.time,"sleep"):
            r=self.act(region=self.area,settleMs=300)
        self.native.assert_called_once()
        data=r["structuredContent"]
        self.assertEqual((data["frame"]["captureId"],data["regionSamples"]),("b",2))

    def test_settle_changed_console(self):
        ok=self.console.return_value
        self.console.side_effect=[ok,dict(ok,console_session_id="other")]
        r=self.act(region=self.area,settleMs=300)
        self.native.assert_called_once()
        self.get.assert_called_once()
        self.assertFalse(r["structuredContent"]["screenshot_ok"])

    def test_duplicate_frame(self):
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            view._region_capture(self.get,self.area,lambda:True,0)

    def test_no_replay_on_read_failure(self):
        self.get.side_effect=[self.get.return_value,ValueError("revoked")]
        r=self.act(region=self.area,settleMs=250)
        self.native.assert_called_once()
        self.assertFalse(r["structuredContent"]["screenshot_ok"])
        self.assertEqual(len(r["content"]),1)

    def tiles(self, **kw):
        base=dict(sourceWidth=192,sourceHeight=108,
                  areas=[dict(left=11,top=21,width=15,height=22),dict(left=90,top=40,width=41,height=50)])
        return dict(base,**kw)

    def test_exact_tiles(self):
        r=self.act(tiles=self.tiles())
        d=r["structuredContent"]
        self.assertTrue(d["screenshot_ok"])
        self.assertEqual(d["regionSamples"],1)
        self.assertEqual(d["frame"]["tiles"][1]["row"],22)
        im=Image.open(io.BytesIO(base64.b64decode(r["content"][1]["data"])))
        self.assertEqual(im.size,(41,72))
        for t in d["frame"]["tiles"]:
            x,y,w,h,j=(t[k] for k in ("left","top","width","height","row"))
            self.assertEqual(im.crop((0,j,w,j+h)).tobytes(),
                             Image.open(io.BytesIO(self.jpeg)).crop((x,y,x+w,y+h)).tobytes())
        self.native.assert_called_once()

    def test_tiles_wait(self):
        spec=self.tiles()
        spec["areas"][1]["hint"]="4c"*64
        a=dict(self.image)
        buf=io.BytesIO()
        Image.new("RGB",(192,108),"black").save(buf,format="JPEG")
        a["data"]=base64.b64encode(buf.getvalue()).decode()
        self.get.side_effect=[view._image_result(dict(self.meta,captureId="first"),a),self.get.return_value]
        r=self.act(tiles=spec)
        self.assertTrue(r["structuredContent"]["hintMatched"])
        self.assertEqual(r["structuredContent"]["regionSamples"],2)
        self.assertNotIn("4c"*64,r["content"][0]["text"])
        self.native.assert_called_once()

    def test_tiles_bounded(self):
        spec=self.tiles()
        spec["areas"][0]["hint"]="ff"*64
        self.get.side_effect=[view._image_result(dict(self.meta,captureId=str(i)),self.image) for i in range(6)]
        r=self.act(tiles=spec)
        d=r["structuredContent"]
        self.assertEqual(d["regionSamples"],6)
        self.assertFalse(d["hintMatched"])
        self.assertEqual(d["frame"]["captureId"],"5")
        self.native.assert_called_once()

    def test_tile_inputs(self):
        box=self.tiles()["areas"][0]
        for areas in ([],[box]*11,[dict(box,hint="xx")],[dict(box,left=True)],
                      [dict(box,top=105)], [dict(box,password="bad")]):
            with self.assertRaises(ValueError):self.act(tiles=self.tiles(areas=areas))
        with self.assertRaises(ValueError):self.act(tiles=self.tiles(),region=self.area)
        with self.assertRaises(ValueError):self.act(tiles=self.tiles(),pointerPreview=True)
        self.native.assert_not_called()

    def test_tiles_no_replay(self):
        spec=self.tiles()
        spec["areas"][1]["hint"]="00"*64
        r=self.act(tiles=spec)
        self.assertFalse(r["structuredContent"]["screenshot_ok"])
        self.native.assert_called_once()
        self.assertEqual(len(r["content"]),1)

    def test_tiles_lost_desktop(self):
        self.console.side_effect=[self.console.return_value,{}]
        r=self.act(tiles=self.tiles())
        self.assertFalse(r["structuredContent"]["screenshot_ok"])
        self.native.assert_called_once()
        self.assertEqual(len(r["content"]),1)

    def test_exact(self):
        reply=self.act(region=self.area)
        self.native.assert_called_once()
        data=reply["structuredContent"]
        self.assertTrue(data["screenshot_ok"] and data["inputReturned"])
        self.assertEqual(data,json.loads(reply["content"][0]["text"]))
        self.assertEqual(data["frame"]["captureId"],"live")
        self.assertEqual(data["frame"]["capture"],dict(left=5,top=10,width=67,height=46))
        self.assertEqual(reply["content"][1]["mimeType"],"image/png")
        actual=Image.open(io.BytesIO(base64.b64decode(reply["content"][1]["data"])))
        self.assertEqual(actual.tobytes(),Image.open(io.BytesIO(self.jpeg)).crop((5,10,72,56)).tobytes())

    def test_existing_client(self):
        self.assertEqual(self.act()["content"][1],self.image)
        tool={"name":"press_keys","inputSchema":{"properties":{}}}
        self.assertIn("region",view.visual_schema(tool)["inputSchema"]["properties"]["visual"]["properties"])
        self.assertNotIn("region",view.visual_schema(tool,allow_region=False)["inputSchema"]["properties"]["visual"]["properties"])

    def test_invalid_before_input(self):
        for v in [None,True,{},dict(self.area,left=-1),dict(self.area,height=True),dict(self.area,width=0),
                  dict(self.area,top=80),dict(self.area,left=1.5),dict(self.area,q=20),
                  dict(self.area,width=1200,height=950,sourceWidth=1280,sourceHeight=960)]:
            with self.assertRaises(ValueError):self.act(region=v)
        with self.assertRaises(ValueError):self.act(region=self.area,pointerPreview=True)
        self.native.assert_not_called()
        self.call.assert_not_called()

    def no_replay(self,area):
        r=self.act(region=area)
        self.native.assert_called_once()
        self.assertTrue(r["structuredContent"]["inputReturned"])
        self.assertFalse(r["structuredContent"]["screenshot_ok"])
        self.assertNotIn("frame",r["structuredContent"])
        self.assertEqual(len(r["content"]),1)

    def test_geometry_changed(self):
        self.no_replay(dict(self.area,sourceWidth=193))

    def test_corrupt(self):
        self.image["data"]="not/an/image"
        self.no_replay(self.area)

    def test_console_changed(self):
        ok=self.console.return_value
        self.console.side_effect=[ok,dict(ok,console_session_id="B")]
        self.no_replay(self.area)

    def test_reject_stale(self):
        self.state["revision"]="e"*32
        with self.assertRaises(ValueError): self.act(region=self.area)
        self.native.assert_not_called()

if __name__=="__main__":
    unittest.main()


"""Render the embedded UI with fictitious data, never open the framebuffer."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "apps" / "Guard"))
from clockface import clock
from editor import Editor, STANDARD
from panel import Screen
from touch_ui import slide_frame


def check():
    ui = Screen()
    owner = dict(user="guest@example.org", ip="192.0.2.18", role="guest", minutes=8)
    editor = Editor(dict(name=owner["user"], version=1, id=2, auto=False,
                         enabled=True, tools=list(STANDARD)))
    frames = [clock(29950058, 1),
              ui.session(owner, ui.session_pages(owner), 0, False, 0, "active"),
              editor.paint(ui, 1),
              slide_frame(ui, "Отключить сеанс?", owner["user"], 121, False)]
    assert all(im.size == (320, 172) for im in frames)
    assert not editor.changed
    editor.choose("mouse")
    assert editor.changed
    print("Guard · clock, session, permissions and swipe rendered")


if __name__ == "__main__":
    check()

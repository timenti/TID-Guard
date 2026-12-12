"""Equivalent RGB565 pack using Pillow's native band operations."""
R=[v&248 for v in range(256)]
GH=[v>>5 for v in range(256)]
GL=[(v&28)<<3 for v in range(256)]
B=[v>>3 for v in range(256)]
def pack565(rotated):
    from PIL import ImageChops
    red,green,blue=rotated.split()
    high=ImageChops.add(red.point(R),green.point(GH))
    low=ImageChops.add(blue.point(B),green.point(GL))
    out=bytearray(rotated.width*rotated.height*2)
    out[0::2]=low.tobytes()
    out[1::2]=high.tobytes()
    return bytes(out)

"""Ceiling / Fisheye (feet) COG: test vectors and wiring. python tests/test_ceiling_cog.py"""
import re
from native_harness import APP, function, run

source = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")
vod = function(source, "static void VOD_Data(")
if not re.search(r"rotate_bbox\(obj->x, obj->y, obj->w, obj->h, &rx, &ry, &rw, &rh, L->rotation\);.*?"
                 r"else if \(L->cog == 2\) \{\s*od_ceiling_cog\(rx, ry, rw, rh, L->aspect, &cx, &cy\);", vod, re.S):
    raise SystemExit("VOD_Data must give od_ceiling_cog the rotated box and the lens's frame aspect when cog is 2")
config = function(source, "void ObjectDetection_Config(")
if not re.search(r"L->rotation = [^;]*;\s*L->aspect = od_frame_aspect\(aspect \? aspect : ACAP_DEVICE_Prop\(\"aspect\"\), L->rotation\);",
                 config):
    raise SystemExit("ObjectDetection_Config must set the lens aspect from its sensor (or the device) and the new rotation")

defines = "\n".join(re.search(r"^#define %s\s+\S+" % name, source, re.M).group(0)
                    for name in ("CEILING_COG_RAMP_DISTANCE", "CEILING_COG_WIDTH_FRACTION",
                                 "CEILING_COG_FEET_FRACTION", "CEILING_COG_NADIR_SIZE"))
helpers = function(source, "static void od_ceiling_cog(") + "\n" + function(source, "static double od_frame_aspect(")

# Kundportal's ActivityMapsHelperTests must use the same vectors; DataQ rounds them to integers.
run(r'''
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#define CHECK_COG(x, y, w, h, ex, ey) do { int cx, cy; od_ceiling_cog(x, y, w, h, 1.0, &cx, &cy); \
    if (fabs(cx - (ex)) > 0.5 + 1e-9 || fabs(cy - (ey)) > 0.5 + 1e-9) { \
        fprintf(stderr, "Failed at %d: box (%d,%d,%d,%d) gave (%d,%d), expected (%g,%g)\n", \
                __LINE__, x, y, w, h, cx, cy, (double)(ex), (double)(ey)); exit(1); } } while (0)
#define CHECK_ASPECT(text, rotation, expected) do { double a = od_frame_aspect(text, rotation); \
    if (fabs(a - (expected)) > 1e-9) { \
        fprintf(stderr, "Failed at %d: aspect %s turned %d gave %g, expected %g\n", \
                __LINE__, text ? text : "NULL", rotation, a, (double)(expected)); exit(1); } } while (0)
#define FAIL(...) do { fprintf(stderr, __VA_ARGS__); exit(1); } while (0)
''' + defines + "\n" + helpers + r'''
int main(void) {
    CHECK_COG(450, 450, 100, 100, 500, 500);          /* centred on the image centre */
    CHECK_COG(430, 480, 40, 40, 460.161365, 500);     /* sqrt ramp: about half way to the edge */
    CHECK_COG(75, 475, 50, 50, 122, 500);             /* on an axis: the box edge less the feet radius */
    CHECK_COG(25, 475, 50, 50, 72, 500);              /* further out: same */
    CHECK_COG(150, 150, 100, 100, 242.5, 242.5);      /* diagonal: stops short of the corner (250,250) */
    CHECK_COG(70, 400, 60, 200, 122.2, 500);          /* tall box: never past the box edge */
    CHECK_COG(50, 400, 100, 100, 143.666667, 455.458333); /* straight toward the centre, not to the corner */
    CHECK_COG(460, 450, 100, 100, 505, 500);          /* near the centre: half the offset for this size */
    CHECK_COG(370, 350, 300, 300, 505, 500);          /* large box under the camera keeps a quarter of */
    CHECK_COG(410, 350, 300, 300, 515, 500);          /*   the offset, so people there do not collapse */
    CHECK_COG(450, 350, 300, 300, 525, 500);          /*   onto the image centre */
    CHECK_COG(380, 380, 300, 300, 507.5, 507.5);      /*   on the diagonal too */
    CHECK_COG(1000, 480, 40, 40, 1000, 500);          /* clamped to the frame */
    CHECK_COG(-40, 480, 40, 40, 0, 500);

    /* Walking out from the centre, any box size: the point moves on, never back, never passes the
     * box centre, and keeps at least 50 / (50 + size / 2) of the offset, so it leaves the centre. */
    for (int size = 20; size <= 400; size += 20) {
        for (int diagonal = 0; diagonal <= 1; diagonal++) {
            int last = 500;
            for (int d = 0; d <= 400; d++) {
                int x = 500 + d - size / 2, y = diagonal ? x : 500 - size / 2, cx, cy;
                od_ceiling_cog(x, y, size, size, 1.0, &cx, &cy);
                double floor_offset = d * 50.0 / (50.0 + size / 2.0);
                if (cx < last || cx > 500 + d || cx - 500 < floor_offset - 0.5
                    || (diagonal ? cy != cx : cy != 500))
                    FAIL("Failed: size %d %s, offset %d gave (%d,%d) after %d\n", size,
                         diagonal ? "diagonal" : "axis", d, cx, cy, last);
                last = cx;
            }
        }
    }

    /* A 4:3 frame squeezes x by 3/4. The same person must land on the same point: the result is
     * the square-frame point squeezed the same way, within rounding. */
    for (int w = 8; w <= 160; w += 24) for (int x = 0; x <= 1000 - w; x += 8) for (int y = 0; y <= 960; y += 30) {
        int h = w + 12, sx, sy, cx, cy;
        od_ceiling_cog(x, y, w, h, 1.0, &sx, &sy);
        od_ceiling_cog(500 + (x - 500) * 3 / 4, y, w * 3 / 4, h, 4.0 / 3.0, &cx, &cy);
        if (fabs(cx - (500 + (sx - 500) * 0.75)) > 1.0 || abs(cy - sy) > 1)
            FAIL("Failed: box (%d,%d,%d,%d) gave (%d,%d) in a square frame but (%d,%d) in 4:3\n",
                 x, y, w, h, sx, sy, cx, cy);
    }

    CHECK_ASPECT("1:1", 0, 1.0);
    CHECK_ASPECT("16:9", 0, 16.0 / 9.0);
    CHECK_ASPECT("16:9", 180, 16.0 / 9.0);
    CHECK_ASPECT("16:9", 90, 9.0 / 16.0);
    CHECK_ASPECT("4:3", 270, 3.0 / 4.0);
    CHECK_ASPECT(NULL, 0, 1.0);
    CHECK_ASPECT("", 90, 1.0);
    CHECK_ASPECT("wide", 0, 1.0);
    CHECK_ASPECT("0:9", 0, 1.0);
    puts("PASS: Ceiling / Fisheye (feet) COG vectors, walk-out, 4:3 frame and aspect parsing.");
    return 0;
}
''')

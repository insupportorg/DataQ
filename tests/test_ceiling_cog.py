"""Ceiling (Fisheye) COG matches Kundportal's "Towards image center". python tests/test_ceiling_cog.py"""
import re
from native_harness import APP, function, run

source = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")
if "od_ceiling_cog(" not in function(source, "static void VOD_Data("):
    raise SystemExit("od_ceiling_cog is not wired into VOD_Data")

defines = "\n".join(re.search(r"^#define %s\s+\S+" % name, source, re.M).group(0)
                    for name in ("CEILING_COG_RAMP_DISTANCE", "CEILING_COG_WIDTH_FRACTION"))
helper = function(source, "static void od_ceiling_cog(")

# Expected points come from Kundportal's ActivityMapsHelperTests; DataQ rounds them to integers.
run(r'''
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#define CHECK_COG(x, y, w, h, ex, ey) do { int cx, cy; od_ceiling_cog(x, y, w, h, &cx, &cy); \
    if (fabs(cx - (ex)) > 0.5 + 1e-9 || fabs(cy - (ey)) > 0.5 + 1e-9) { \
        fprintf(stderr, "Failed at %d: box (%d,%d,%d,%d) gave (%d,%d), expected (%g,%g)\n", \
                __LINE__, x, y, w, h, cx, cy, (double)(ex), (double)(ey)); exit(1); } } while (0)
''' + defines + "\n" + helper + r'''
int main(void) {
    CHECK_COG(450, 450, 100, 100, 500, 500);          /* centred on the image centre */
    CHECK_COG(430, 480, 40, 40, 460, 500);            /* sqrt ramp: half way to the edge */
    CHECK_COG(75, 475, 50, 50, 125, 500);             /* on an axis: reaches the box edge */
    CHECK_COG(25, 475, 50, 50, 75, 500);              /* further out: still the box edge */
    CHECK_COG(150, 150, 100, 100, 242.5, 242.5);      /* diagonal: stops short of the corner (250,250) */
    CHECK_COG(70, 400, 60, 200, 130, 500);            /* tall box: never past the box edge */
    CHECK_COG(50, 400, 100, 100, 148.333333, 456.041667); /* straight toward the centre, not to the corner */
    CHECK_COG(460, 450, 100, 100, 500, 500);          /* never past the image centre */
    puts("PASS: Ceiling (Fisheye) COG matches Kundportal's towardImageCenter.");
    return 0;
}
''')

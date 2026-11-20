"""Pins how close Ceiling (Fisheye) COG lands to simulated feet. python tests/test_ceiling_cog_accuracy.py

Same simulation as Kundportal's FisheyeFeetAccuracyTests.cs and shapes-fisheye-accuracy.test.cjs. DataQ works on
integer boxes and rounds the point, so its figures are slightly higher than Kundportal's floating-point ones
(mean 2.308, axis 3.751, diagonal 1.026, worst 15.521).
"""
import re
from native_harness import APP, function, run

source = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")
defines = "\n".join(re.search(r"^#define %s\s+\S+" % name, source, re.M).group(0)
                    for name in ("CEILING_COG_RAMP_DISTANCE", "CEILING_COG_WIDTH_FRACTION"))
helper = function(source, "static void od_ceiling_cog(")

run(r'''
#define _USE_MATH_DEFINES
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
''' + defines + "\n" + helper + r'''
static double camera_height;

static void project(double x, double y, double z, double *u, double *v) {
    double theta = atan2(sqrt(x * x + y * y), camera_height - z);
    double azimuth = atan2(y, x);
    double r = 500 * theta / (M_PI / 2);
    *u = 500 + r * cos(azimuth);
    *v = 500 + r * sin(azimuth);
}

static int near(const char *name, double actual, double expected) {
    if (fabs(actual - expected) <= 0.005) return 1;
    fprintf(stderr, "Failed: %s expected %.3f +/- 0.005, got %.6f\n", name, expected, actual);
    return 0;
}

/* Equidistant fisheye on the ceiling looking straight down; 180 deg FOV fills radius 500 of the [0,1000] frame.
 * Camera heights 2.5-5 m, people 1.2-1.95 m: legs radius 0.12 m below 0.9 m, torso 0.22 m to 1.5 m, head
 * 0.11 m (scaled with height). People stand 0.25-8 m from the camera, 0-45 deg from the x axis, feet within
 * radius 470. The box goes in as integers, as DataQ gets it from the camera. */
int main(void) {
    const double heights[] = { 2.5, 3, 4, 5 }, persons[] = { 1.2, 1.75, 1.95 };
    int n = 0, n_axis = 0, n_diag = 0;
    double sum = 0, sum_axis = 0, sum_diag = 0, worst = 0;
    for (int hc = 0; hc < 4; hc++) for (int ph = 0; ph < 3; ph++) {
        camera_height = heights[hc];
        double person = persons[ph], scale = person / 1.75;
        for (int angle = 0; angle <= 45; angle += 5) for (int step = 1; step <= 32; step++) {
            double distance = step * 0.25, phi = angle * M_PI / 180;
            double px = distance * cos(phi), py = distance * sin(phi);
            double x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9, u, v;
            for (int i = 0; i <= 20; i++) {
                double z = person * i / 20;
                double radius = (z < 0.9 * scale ? 0.12 : z <= 1.5 * scale ? 0.22 : 0.11) * scale;
                for (int a = 0; a < 360; a += 5) {
                    project(px + radius * cos(a * M_PI / 180), py + radius * sin(a * M_PI / 180), z, &u, &v);
                    x0 = fmin(x0, u); y0 = fmin(y0, v); x1 = fmax(x1, u); y1 = fmax(y1, v);
                }
            }
            double fx, fy;
            project(px, py, 0, &fx, &fy);
            if (sqrt((fx - 500) * (fx - 500) + (fy - 500) * (fy - 500)) > 470) continue;

            int bx = (int)lround(x0), by = (int)lround(y0), bw = (int)lround(x1 - x0), bh = (int)lround(y1 - y0);
            int cx, cy;
            od_ceiling_cog(bx, by, bw, bh, &cx, &cy);
            double error = sqrt((cx - fx) * (cx - fx) + (cy - fy) * (cy - fy));
            n++; sum += error; if (error > worst) worst = error;
            if (angle == 0) { n_axis++; sum_axis += error; }
            if (angle == 45) { n_diag++; sum_diag += error; }
        }
    }
    if (n != 3840) { fprintf(stderr, "Failed: expected 3840 samples, got %d\n", n); return 1; }
    /* Measured 2026-11-20 (units of the [0,1000] frame). */
    int ok = near("mean", sum / n, 2.370)
           & near("on an axis", sum_axis / n_axis, 3.773)
           & near("on a diagonal", sum_diag / n_diag, 1.142)
           & near("worst", worst, 15.774);
    if (!ok) return 1;
    printf("PASS: Ceiling (Fisheye) COG error to simulated feet: mean %.3f, axis %.3f, diagonal %.3f, worst %.3f.\n",
           sum / n, sum_axis / n_axis, sum_diag / n_diag, worst);
    return 0;
}
''')

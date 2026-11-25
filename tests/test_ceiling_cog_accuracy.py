"""Pins how close Ceiling / Fisheye (feet) COG lands to simulated feet. python tests/test_ceiling_cog_accuracy.py

The grid is the same simulation as Kundportal's FisheyeFeetAccuracyTests.cs and shapes-fisheye-accuracy.test.cjs.
DataQ works on integer boxes and rounds the point, so its figures are slightly higher than floating-point ones; with
this formula Kundportal's should read mean 1.637, axis 1.235, diagonal 1.024, worst 6.519. It also checks a 4:3 frame
and a walk out from under the camera.
"""
import re
from native_harness import APP, function, run

source = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")
defines = "\n".join(re.search(r"^#define %s\s+\S+" % name, source, re.M).group(0)
                    for name in ("CEILING_COG_RAMP_DISTANCE", "CEILING_COG_WIDTH_FRACTION",
                                 "CEILING_COG_FEET_FRACTION", "CEILING_COG_NADIR_SIZE"))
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

/* Equidistant fisheye on the ceiling looking straight down; 180 deg FOV fills radius 500 in units of the frame
 * height. People 1.2-1.95 m: legs radius 0.12 m below 0.9 m, torso 0.22 m to 1.5 m, head 0.11 m (scaled with
 * height). A person stands at (px, py) m from under the camera. The box goes in as integers, as DataQ gets it from
 * the camera; on a frame wider than tall (aspect > 1) the [0,1000] x axis spans the width, squeezing x. Returns the
 * distance from the feet to the COG in units of the frame height, and the COG and feet distances from the centre. */
static double cog_error(double px, double py, double person, double aspect, double *cog_r, double *feet_r) {
    double scale = person / 1.75, x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9, u, v, fx, fy;
    for (int i = 0; i <= 20; i++) {
        double z = person * i / 20;
        double radius = (z < 0.9 * scale ? 0.12 : z <= 1.5 * scale ? 0.22 : 0.11) * scale;
        for (int a = 0; a < 360; a += 5) {
            project(px + radius * cos(a * M_PI / 180), py + radius * sin(a * M_PI / 180), z, &u, &v);
            x0 = fmin(x0, u); y0 = fmin(y0, v); x1 = fmax(x1, u); y1 = fmax(y1, v);
        }
    }
    x0 = 500 + (x0 - 500) / aspect;
    x1 = 500 + (x1 - 500) / aspect;
    int bx = (int)lround(x0), by = (int)lround(y0), bw = (int)lround(x1 - x0), bh = (int)lround(y1 - y0), cx, cy;
    od_ceiling_cog(bx, by, bw, bh, aspect, &cx, &cy);
    double gx = 500 + (cx - 500) * aspect, gy = cy;
    project(px, py, 0, &fx, &fy);
    if (cog_r) *cog_r = sqrt((gx - 500) * (gx - 500) + (gy - 500) * (gy - 500));
    if (feet_r) *feet_r = sqrt((fx - 500) * (fx - 500) + (fy - 500) * (fy - 500));
    return sqrt((gx - fx) * (gx - fx) + (gy - fy) * (gy - fy));
}

/* Camera heights 2.5-5 m; people stand 0.25-8 m from the camera, 0-45 deg from the x axis, feet within radius 470. */
static int grid(const char *frame, double aspect, double mean, double axis, double diagonal, double worst) {
    const double heights[] = { 2.5, 3, 4, 5 }, persons[] = { 1.2, 1.75, 1.95 };
    int n = 0, n_axis = 0, n_diag = 0;
    double sum = 0, sum_axis = 0, sum_diag = 0, max = 0, feet_r;
    for (int hc = 0; hc < 4; hc++) for (int ph = 0; ph < 3; ph++) {
        camera_height = heights[hc];
        for (int angle = 0; angle <= 45; angle += 5) for (int step = 1; step <= 32; step++) {
            double distance = step * 0.25, phi = angle * M_PI / 180;
            double error = cog_error(distance * cos(phi), distance * sin(phi), persons[ph], aspect, NULL, &feet_r);
            if (feet_r > 470) continue;
            n++; sum += error; if (error > max) max = error;
            if (angle == 0) { n_axis++; sum_axis += error; }
            if (angle == 45) { n_diag++; sum_diag += error; }
        }
    }
    if (n != 3840) { fprintf(stderr, "Failed: %s expected 3840 samples, got %d\n", frame, n); return 0; }
    char name[64];
    int ok = 1;
    snprintf(name, sizeof name, "%s mean", frame);          ok &= near(name, sum / n, mean);
    snprintf(name, sizeof name, "%s on an axis", frame);    ok &= near(name, sum_axis / n_axis, axis);
    snprintf(name, sizeof name, "%s on a diagonal", frame); ok &= near(name, sum_diag / n_diag, diagonal);
    snprintf(name, sizeof name, "%s worst", frame);         ok &= near(name, max, worst);
    if (ok) printf("%s frame: mean %.3f, axis %.3f, diagonal %.3f, worst %.3f.\n",
                   frame, sum / n, sum_axis / n_axis, sum_diag / n_diag, max);
    return ok;
}

/* Walking out from right under the camera in 2 cm steps to 1.5 m, at 0, 20 and 45 deg, ceilings 2.2-5 m. The point
 * must never stick at the image centre while the feet have left it, and over every 20 cm it must move 0.5-1.5 times
 * as far as the feet do, so trackers see the walk instead of an idle person. */
static int walk(double mean, double worst) {
    const double heights[] = { 2.2, 2.5, 3, 4, 5 }, persons[] = { 1.2, 1.75, 1.95 }, angles[] = { 0, 20, 45 };
    enum { STEPS = 76, WINDOW = 10 };
    int n = 0;
    double sum = 0, max = 0, lowest = 1e9, highest = 0;
    for (int hc = 0; hc < 5; hc++) for (int ph = 0; ph < 3; ph++) for (int an = 0; an < 3; an++) {
        camera_height = heights[hc];
        double phi = angles[an] * M_PI / 180, cog_r[STEPS], feet_r[STEPS];
        for (int step = 0; step < STEPS; step++) {
            double distance = step * 0.02;
            double error = cog_error(distance * cos(phi), distance * sin(phi), persons[ph], 1.0, &cog_r[step], &feet_r[step]);
            if (cog_r[step] < 0.5 && feet_r[step] > 10) {
                fprintf(stderr, "Failed: stuck at the image centre with the feet %.1f away (camera %.1f m, person %.2f m, "
                        "%.0f deg, %.2f m out)\n", feet_r[step], heights[hc], persons[ph], angles[an], distance);
                return 0;
            }
            n++; sum += error; if (error > max) max = error;
        }
        for (int step = 0; step + WINDOW < STEPS; step++) {
            double ratio = (cog_r[step + WINDOW] - cog_r[step]) / (feet_r[step + WINDOW] - feet_r[step]);
            if (ratio < lowest) lowest = ratio;
            if (ratio > highest) highest = ratio;
        }
    }
    if (lowest < 0.5 || highest > 1.5) {
        fprintf(stderr, "Failed: over 20 cm the point moved %.2f-%.2f times as far as the feet, expected 0.5-1.5\n",
                lowest, highest);
        return 0;
    }
    int ok = near("walk mean", sum / n, mean) & near("walk worst", max, worst);
    if (ok) printf("Walk from under the camera: mean %.3f, worst %.3f, point moves %.2f-%.2f times the feet.\n",
                   sum / n, max, lowest, highest);
    return ok;
}

int main(void) {
    /* Measured 2026-11-20 (units of the frame height). */
    int ok = grid("Square", 1.0, 1.739, 1.287, 1.126, 6.730)
           & grid("4:3", 4.0 / 3.0, 1.773, 1.302, 1.205, 6.777)
           & walk(2.135, 7.319);
    if (!ok) return 1;
    puts("PASS: Ceiling / Fisheye (feet) COG error to simulated feet.");
    return 0;
}
''')

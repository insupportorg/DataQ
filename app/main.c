/*
 * main.c
 * ACAP Object Detection Application Main Entry Point
 *
 * Integrates VOD, ObjectDetection, MQTT, and ACAP for real-time detection,
 * tracking, and event publishing.
 *
 * Author: Fred Juhlin (2025)
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <syslog.h>
#include <glib.h>
#include <time.h>
#include <glib-unix.h>
#include <signal.h>
#include <math.h>

#include <vdo/vdo-stream.h>
#include <vdo/vdo-buffer.h>
#include <vdo/vdo-map.h>
#include <vdo/vdo-channel.h>
#include <vdo/vdo-frame.h>
#include <vdo/vdo-error.h>

#include "cJSON.h"
#include "ACAP.h"
#include "MQTT.h"
#include "ObjectDetection.h"
#include "GeoSpace.h"
#include "Stitch.h"
#include "Lens.h"   // also VOD.h, for the lens count before detection starts

#define APP_PACKAGE "DataQ"

#define LOG(fmt, args...)      { syslog(LOG_INFO, fmt, ## args); printf(fmt, ## args); }
#define LOG_WARN(fmt, args...) { syslog(LOG_WARNING, fmt, ## args); printf(fmt, ## args); }
//#define LOG_TRACE(fmt, args...) { syslog(LOG_WARNING, fmt, ## args); printf(fmt, ## args); }
#define LOG_TRACE(fmt, args...) {}

cJSON* activeTrackers = 0;
cJSON* PreviousPosition = 0;
cJSON* lastPublishedTracker = 0;
cJSON* PathCache = 0;
int lastDetectionListWasEmpty = 0;
int publishEvents = 1;
int publishDetections = 1;
int publishAnomaly = 0;
int publishTracker = 1;
int publishPath = 1;
int publishOccupancy = 0;
int publishStatus = 1;
int publishGeospace = 0;
int publishImage = 0;
enum { MQTT_OFFLINE, MQTT_ANNOUNCEMENT_PENDING, MQTT_ANNOUNCED };
static gint mqttConnectionState;
static unsigned connectionImageLenses; /* Main loop only, reset on each broker connection */
static guint image_noon_timer_id = 0;
int shouldReset = 0;

/* ── Multi-area occupancy ─────────────────────────────────────────── */
#define MAX_AREAS         32
#define MAX_POLY_VERTICES 32

typedef struct {
    cJSON* last;
    cJSON* pending;
    double due;
    cJSON* seen;
    cJSON* acc_sum;          /* periodic publish */
    int    acc_count;
} OccupancyCounter;

typedef struct {
    int    id;
    int    lens;             /* the lens the polygon was drawn on */
    int    active;
    char   name[64];
    int    polygon_count;
    int    poly_x[MAX_POLY_VERTICES];
    int    poly_y[MAX_POLY_VERTICES];
    OccupancyCounter counter;
} OccupancyArea;

static OccupancyArea g_areas[MAX_AREAS];
static int           g_area_count = 0;

/* Whole-frame fallback state per lens (used for a lens with no areas) */
static OccupancyCounter g_fallback[LENS_MAX + 1];

/* Periodic publish state */
static guint   g_periodic_timer_id  = 0;
static cJSON*  g_occ_options;  /* global options used for the current samples */
static int     g_occ_periodic       = 0;     /* 0 = on_change, 1 = periodic */
static int     g_occ_interval_sec   = 300;   /* default 5 min               */


/* Attach a nested "box" to a path point from the named tracker fields.
 * The current-position box lives in x/y/w/h; the birth-position box (used for
 * the first path point, which is anchored at bx/by) lives in bbx/bby/bbw/bbh. */
static void Path_Add_Box_From(cJSON* pos, cJSON* tracker,
                              const char* kx, const char* ky,
                              const char* kw, const char* kh) {
    cJSON* bx = cJSON_GetObjectItem(tracker, kx);
    cJSON* by = cJSON_GetObjectItem(tracker, ky);
    cJSON* bw = cJSON_GetObjectItem(tracker, kw);
    cJSON* bh = cJSON_GetObjectItem(tracker, kh);
    cJSON* box = cJSON_CreateObject();
    cJSON_AddNumberToObject(box, "x", bx ? bx->valuedouble : 0);
    cJSON_AddNumberToObject(box, "y", by ? by->valuedouble : 0);
    cJSON_AddNumberToObject(box, "w", bw ? bw->valuedouble : 0);
    cJSON_AddNumberToObject(box, "h", bh ? bh->valuedouble : 0);
    cJSON_AddItemToObject(pos, "box", box);
}

static void Path_Add_Box(cJSON* pos, cJSON* tracker) {
    Path_Add_Box_From(pos, tracker, "x", "y", "w", "h");
}

/* The highest confidence a tracker message shows for its object: maxConfidence, the highest
 * since the object passed the scene filter, or confidence from a message without it. */
static int Path_Tracker_Confidence(cJSON* tracker) {
    cJSON* item = cJSON_GetObjectItem(tracker, "maxConfidence");
    if (!item)
        item = cJSON_GetObjectItem(tracker, "confidence");
    return item ? item->valueint : 0;
}

/* A path's confidence is the highest during tracking, so a consumer filtering paths by the
 * scene confidence keeps every path DataQ publishes. The frame that passed the filter is
 * seldom a path update itself, and timer repeats do not update paths at all. */
static void Path_Raise_Confidence(cJSON* path, int confidence) {
    cJSON* item = cJSON_GetObjectItem(path, "confidence");
    if (!item)
        cJSON_AddNumberToObject(path, "confidence", confidence);
    else if (confidence > item->valueint)
        cJSON_SetNumberValue(item, confidence);
}

/* classConfidence comes from every observation of the segment, including stationary
 * frames between path updates. Both tracker and path keep it internal to stitching. */
static void Path_Update_Class(cJSON* path, cJSON* tracker, const char* label) {
    cJSON* pathClass = cJSON_GetObjectItem(path, "class");
    int changed = pathClass && strcmp(pathClass->valuestring, label) != 0;
    if (!pathClass)
        cJSON_AddStringToObject(path, "class", label);
    else if (changed)
        cJSON_SetValuestring(pathClass, label);

    cJSON* peak = cJSON_GetObjectItem(tracker, "classConfidence");
    cJSON* saved = cJSON_GetObjectItem(path, "classConfidence");
    // Older messages only have individual scores after an observed class change.
    if (!peak && !changed && !saved) return;
    cJSON* item = peak ? peak : cJSON_GetObjectItem(tracker, "confidence");
    int confidence = item ? item->valueint : 0;
    if (!saved)
        cJSON_AddNumberToObject(path, "classConfidence", confidence);
    else if (peak || changed || confidence > saved->valueint)
        cJSON_SetNumberValue(saved, confidence);
}

cJSON* ProcessPaths(cJSON* tracker) {
    if (!PathCache)
        PathCache = cJSON_CreateObject();

    const char* id = cJSON_GetObjectItem(tracker, "id") ?
                     cJSON_GetObjectItem(tracker, "id")->valuestring : 0;
    if (!id) return 0;

    const char* class = cJSON_GetObjectItem(tracker, "class") ?
                        cJSON_GetObjectItem(tracker, "class")->valuestring : 0;
    if (!class) return 0;

    int active = cJSON_GetObjectItem(tracker, "active") ?
                 cJSON_GetObjectItem(tracker, "active")->type == cJSON_True : 0;

    // Each lens has its own geospace calibration
    int lens = Lens_Of_Payload(tracker);

    int confidence = Path_Tracker_Confidence(tracker);
    double age = cJSON_GetObjectItem(tracker, "age") ?
                 cJSON_GetObjectItem(tracker, "age")->valuedouble : 0;
    double distance = cJSON_GetObjectItem(tracker, "distance") ?
                      cJSON_GetObjectItem(tracker, "distance")->valuedouble : 0;

    // Movement can precede the first nonzero rounded age. An exit always finalizes its path.
    if (active && (!confidence || !distance)) return 0;

    // Get timestamps from tracker (passed from ObjectDetection.c)
    double currentTimestamp = cJSON_GetObjectItem(tracker, "timestamp") ?
                              cJSON_GetObjectItem(tracker, "timestamp")->valuedouble : 0;

    double previousTimestamp = cJSON_GetObjectItem(tracker, "previousTimestamp") ?
                               cJSON_GetObjectItem(tracker, "previousTimestamp")->valuedouble : currentTimestamp;

    cJSON* path = cJSON_GetObjectItem(PathCache, id);

    if (!path && active) {
        // ============================================================
        // NEW PATH CREATION - First time seeing this tracker
        // ============================================================
        path = cJSON_CreateObject();
        Path_Update_Class(path, tracker, class);
        cJSON_AddNumberToObject(path, "confidence", confidence);
        cJSON_AddNumberToObject(path, "age", age);
        cJSON_AddNumberToObject(path, "distance", distance);

        if (cJSON_GetObjectItem(tracker, "color"))
            cJSON_AddStringToObject(path, "color", cJSON_GetObjectItem(tracker, "color")->valuestring);
        if (cJSON_GetObjectItem(tracker, "color2"))
            cJSON_AddStringToObject(path, "color2", cJSON_GetObjectItem(tracker, "color2")->valuestring);

        cJSON* dxItem = cJSON_GetObjectItem(tracker, "dx");
        cJSON* dyItem = cJSON_GetObjectItem(tracker, "dy");
        cJSON* bxItem = cJSON_GetObjectItem(tracker, "bx");
        cJSON* byItem = cJSON_GetObjectItem(tracker, "by");

        cJSON_AddNumberToObject(path, "dx", dxItem ? dxItem->valuedouble : 0);
        cJSON_AddNumberToObject(path, "dy", dyItem ? dyItem->valuedouble : 0);
        cJSON_AddNumberToObject(path, "bx", bxItem ? bxItem->valuedouble : 0);
        cJSON_AddNumberToObject(path, "by", byItem ? byItem->valuedouble : 0);

        double birthTime = cJSON_GetObjectItem(tracker, "birth") ?
                          cJSON_GetObjectItem(tracker, "birth")->valuedouble : currentTimestamp;
        cJSON* birthDwellItem = cJSON_GetObjectItem(tracker, "birthDwell");
        double birthDwell = birthDwellItem ? birthDwellItem->valuedouble :
                            fmax(0.0, (currentTimestamp - birthTime) / 1000.0);
        cJSON_AddNumberToObject(path, "timestamp", birthTime);
        cJSON_AddNumberToObject(path, "dwell", birthDwell);
        cJSON_AddStringToObject(path, "id", id);
        Lens_Add_To_Payload(path, lens);
        // For Stitch.c: it went on from where scene maxStill hid the object
        if (cJSON_IsTrue(cJSON_GetObjectItem(tracker, "resumed")))
            cJSON_AddTrueToObject(path, "resumed");

        cJSON* face = cJSON_GetObjectItem(tracker, "face");
        if (face) cJSON_AddBoolToObject(path, "face", cJSON_IsTrue(face));
        cJSON* hat = cJSON_GetObjectItem(tracker, "hat");
        if (hat) cJSON_AddStringToObject(path, "hat", hat->valuestring);

        double blat = 0, blon = 0;
        int geo_success_birth = 0;
        if (bxItem && byItem)
            geo_success_birth = GeoSpace_transform(lens, bxItem->valueint, byItem->valueint, &blat, &blon);

        cJSON* pathArr = cJSON_CreateArray();

        // Position 0: Birth position (bx, by)
        cJSON* pos1 = cJSON_CreateObject();
        cJSON_AddNumberToObject(pos1, "x", bxItem ? bxItem->valuedouble : 0);
        cJSON_AddNumberToObject(pos1, "y", byItem ? byItem->valuedouble : 0);
        cJSON_AddNumberToObject(pos1, "d", birthDwell);
        cJSON_AddNumberToObject(pos1, "t", birthTime / 1000.0);  // Epoch seconds for stitch matching
        if (geo_success_birth) {
            cJSON_AddNumberToObject(pos1, "lat", round(blat * 1e6) / 1e6);
            cJSON_AddNumberToObject(pos1, "lon", round(blon * 1e6) / 1e6);
        }
        Path_Add_Box_From(pos1, tracker, "bbx", "bby", "bbw", "bbh");
        cJSON_AddItemToArray(pathArr, pos1);

        // Position 1: Current position (cx, cy)
        cJSON* cxNew = cJSON_GetObjectItem(tracker, "cx");
        cJSON* cyNew = cJSON_GetObjectItem(tracker, "cy");
        if (!cxNew || !cyNew) return 0;
        double clat = 0, clon = 0;
        int geo_success_current = GeoSpace_transform(lens, cxNew->valueint, cyNew->valueint, &clat, &clon);
        cJSON* pos2 = cJSON_CreateObject();
        cJSON_AddNumberToObject(pos2, "x", cxNew->valuedouble);
        cJSON_AddNumberToObject(pos2, "y", cyNew->valuedouble);
        cJSON_AddNumberToObject(pos2, "d", 0);  // Will be updated on next tracker update
        cJSON_AddNumberToObject(pos2, "t", currentTimestamp / 1000.0);  // Epoch seconds for stitch matching
        if (geo_success_current) {
            cJSON_AddNumberToObject(pos2, "lat", round(clat * 1e6) / 1e6);
            cJSON_AddNumberToObject(pos2, "lon", round(clon * 1e6) / 1e6);
        }
        Path_Add_Box(pos2, tracker);
        cJSON_AddItemToArray(pathArr, pos2);

        cJSON_AddItemToObject(path, "path", pathArr);
        cJSON_AddItemToObject(PathCache, id, path);

        // NO PreviousTimestamp cache operations needed anymore!

        return 0;
    }

    if (path && active) {
        // ============================================================
        // UPDATE EXISTING PATH - Tracker still active
        // ============================================================
        Path_Update_Class(path, tracker, class);
        Path_Raise_Confidence(path, confidence);
        cJSON_ReplaceItemInObject(path, "age", cJSON_Duplicate(cJSON_GetObjectItem(tracker, "age"), 1));
        cJSON_ReplaceItemInObject(path, "distance", cJSON_Duplicate(cJSON_GetObjectItem(tracker, "distance"), 1));

        if (cJSON_GetObjectItem(tracker, "color"))
            cJSON_ReplaceItemInObject(path, "color", cJSON_Duplicate(cJSON_GetObjectItem(tracker, "color"), 1));
        if (cJSON_GetObjectItem(tracker, "color2"))
            cJSON_ReplaceItemInObject(path, "color2", cJSON_Duplicate(cJSON_GetObjectItem(tracker, "color2"), 1));

        cJSON_ReplaceItemInObject(path, "dx", cJSON_Duplicate(cJSON_GetObjectItem(tracker, "dx"), 1));
        cJSON_ReplaceItemInObject(path, "dy", cJSON_Duplicate(cJSON_GetObjectItem(tracker, "dy"), 1));

        cJSON* face = cJSON_GetObjectItem(tracker, "face");
        if (face) cJSON_ReplaceItemInObject(path, "face", cJSON_Duplicate(face, 1));
        cJSON* hat = cJSON_GetObjectItem(tracker, "hat");
        if (hat) cJSON_ReplaceItemInObject(path, "hat", cJSON_Duplicate(hat, 1));

        cJSON* pathArr = cJSON_GetObjectItem(path, "path");
        int pathLen = cJSON_GetArraySize(pathArr);

        if (pathLen >= 2) {
            // Update the LAST position's duration — this is where the object WAS
            // between the previous tracker event and this new movement event
            cJSON* lastPos = cJSON_GetArrayItem(pathArr, pathLen - 1);

            // Calculate duration: time object spent at that position
            double duration = (currentTimestamp - previousTimestamp) / 1000.0; // Convert ms to seconds
            cJSON_ReplaceItemInObject(lastPos, "d", cJSON_CreateNumber(duration));
        }

        // Update dwell = max time spent at any single sampled position
        double maxDwell = 0.0;
        for (int i = 0; i < pathLen; ++i) {
            cJSON* pos = cJSON_GetArrayItem(pathArr, i);
            cJSON* d_item = cJSON_GetObjectItem(pos, "d");
            if (d_item && d_item->valuedouble > maxDwell)
                maxDwell = d_item->valuedouble;
        }
        cJSON* dwell_item = cJSON_GetObjectItem(path, "dwell");
        if (dwell_item)
            cJSON_SetNumberValue(dwell_item, maxDwell);

        // Add NEW position with d=0 (will be calculated on next update or exit)
        cJSON* cxUpd = cJSON_GetObjectItem(tracker, "cx");
        cJSON* cyUpd = cJSON_GetObjectItem(tracker, "cy");
        if (!cxUpd || !cyUpd) return 0;
        double lat = 0, lon = 0;
        int geo_success_upd = GeoSpace_transform(lens, cxUpd->valueint, cyUpd->valueint, &lat, &lon);
        cJSON* pos = cJSON_CreateObject();
        cJSON_AddNumberToObject(pos, "x", cxUpd->valuedouble);
        cJSON_AddNumberToObject(pos, "y", cyUpd->valuedouble);
        cJSON_AddNumberToObject(pos, "d", 0);  // Always 0 for newest position
        cJSON_AddNumberToObject(pos, "t", currentTimestamp / 1000.0);  // Epoch seconds for stitch matching
        if (geo_success_upd) {
            cJSON_AddNumberToObject(pos, "lat", round(lat * 1e6) / 1e6);
            cJSON_AddNumberToObject(pos, "lon", round(lon * 1e6) / 1e6);
        }
        Path_Add_Box(pos, tracker);
        cJSON_AddItemToArray(pathArr, pos);

        // NO PreviousTimestamp cache operations needed anymore!

        return 0;
    }

    if (path && !active) {
        // ============================================================
        // FINALIZE PATH - Object exited scene
        // ============================================================
        cJSON* pathArr = cJSON_GetObjectItem(path, "path");
        int pathLen = cJSON_GetArraySize(pathArr);

        if (pathLen > 1) {
            // The published timestamp stays at the last observation. The final
            // point's duration runs through this exit, covering a hold or the
            // wait until the reaper decides the id is gone.
            cJSON* last = cJSON_GetArrayItem(pathArr, pathLen - 1);
            double exit_ms = ACAP_DEVICE_Timestamp();
            if (exit_ms < currentTimestamp) exit_ms = currentTimestamp;
            double finalDuration = (exit_ms - previousTimestamp) / 1000.0;
            if (finalDuration < 0) finalDuration = 0;
            cJSON_ReplaceItemInObject(last, "d", cJSON_CreateNumber(finalDuration));

            // Calculate final dwell = max time spent at any single sampled position
            double maxDwell = 0.0;
            for (int i = 0; i < pathLen; ++i) {
                cJSON* pos = cJSON_GetArrayItem(pathArr, i);
                cJSON* d_item = cJSON_GetObjectItem(pos, "d");
                if (d_item && d_item->valuedouble > maxDwell)
                    maxDwell = d_item->valuedouble;
            }
            cJSON_ReplaceItemInObject(path, "dwell", cJSON_CreateNumber(maxDwell));

            cJSON_DetachItemFromObject(PathCache, id);

            // FIX #2: Update final age and distance from tracker
            // Ensures path properties match final tracker state
            cJSON_ReplaceItemInObject(path, "age", cJSON_CreateNumber(age));
            cJSON_ReplaceItemInObject(path, "distance", cJSON_CreateNumber(distance));
            Path_Update_Class(path, tracker, class);
            Path_Raise_Confidence(path, confidence);

            // For Stitch.c: scene maxStill hid the object, which is still in view
            if (cJSON_IsTrue(cJSON_GetObjectItem(tracker, "hidden")))
                cJSON_AddTrueToObject(path, "hidden");

            // Update other final metadata
            cJSON* pathAnomalyItem = cJSON_GetObjectItem(tracker, "anomaly");
            if (pathAnomalyItem && pathAnomalyItem->valuestring)
                cJSON_AddStringToObject(path, "anomaly", pathAnomalyItem->valuestring);
            cJSON* pathMaxSpeedItem = cJSON_GetObjectItem(tracker, "maxSpeed");
            if (pathMaxSpeedItem)
                cJSON_AddNumberToObject(path, "maxSpeed", pathMaxSpeedItem->valuedouble);
            // maxIdle is redundant — dwell already holds that value

            // NO PreviousTimestamp cache cleanup needed anymore!

            return path;
        }

        cJSON_DetachItemFromObject(PathCache, id);
        // NO PreviousTimestamp cache cleanup needed anymore!
        cJSON_Delete(path);
        return 0;
    }

    return 0;
}


static guint anomaly_timeout_id = 0;

static gboolean
Clear_Anomaly(gpointer user_data) {
    ACAP_EVENTS_Fire_State("anomaly", 0);
    anomaly_timeout_id = 0; // Reset timeout id
    return FALSE; // Do not reschedule
}

void
Fire_Anomaly() {
    ACAP_EVENTS_Fire_State("anomaly", 1);

    // Cancel any pending timeout
    if (anomaly_timeout_id != 0) {
        g_source_remove(anomaly_timeout_id);
        anomaly_timeout_id = 0;
    }
    // Set a new 2-second timeout (2000 ms)
    anomaly_timeout_id = g_timeout_add(4000, Clear_Anomaly, NULL);
}


G_DEFINE_AUTOPTR_CLEANUP_FUNC(cJSON, cJSON_Delete)

void
Check_Anomaly(cJSON* tracker) {

    int is_human = 0, is_vehicle = 0;
    cJSON* classItem = cJSON_GetObjectItem(tracker, "class");
    if (!classItem || !classItem->valuestring) return;
    const char* label = classItem->valuestring;
    if (strcmp("Human", label) == 0) is_human = 1;
    // If vehicle-like class
    if (strcmp("Car", label) == 0 || strcmp("Truck", label) == 0 ||
        strcmp("Bus", label) == 0 || strcmp("Bike", label) == 0 ||
        strcmp("Other", label) == 0 || strcmp("Veicle", label) == 0)
        is_vehicle = 1;

    // Each lens has its own anomaly areas and statistics
    int lens = Lens_Of_Payload(tracker);
    if (!Lens_Valid(lens)) lens = 1;

    // Save stats: status group humans/vehicles for lens 1, humans_N/vehicles_N for lens N
    cJSON* activeCheck = cJSON_GetObjectItem(tracker, "active");
    if (activeCheck && activeCheck->type == cJSON_False) {
        char group_label[24];
        if (lens > 1)
            snprintf(group_label, sizeof(group_label), "%s_%d", is_human ? "humans" : "vehicles", lens);
        else
            snprintf(group_label, sizeof(group_label), "%s", is_human ? "humans" : "vehicles");
        cJSON* stats;

        stats = ACAP_STATUS_Object(group_label, "directions");
        if(!stats) stats = cJSON_CreateArray();
        while( cJSON_GetArraySize(stats) > 200 )
            cJSON_DeleteItemFromArray(stats, 0);
        cJSON* dirItem = cJSON_GetObjectItem(tracker, "directions");
        cJSON_AddItemToArray(stats, cJSON_CreateNumber(dirItem ? dirItem->valueint : 0));
        ACAP_STATUS_SetObject(group_label, "directions", stats);

        stats = ACAP_STATUS_Object(group_label, "age");
        if(!stats) stats = cJSON_CreateArray();
        cJSON* ageStatItem = cJSON_GetObjectItem(tracker, "age");
        cJSON_AddItemToArray(stats, cJSON_CreateNumber(ageStatItem ? ageStatItem->valuedouble : 0));
        while( cJSON_GetArraySize(stats) > 200 )
            cJSON_DeleteItemFromArray(stats, 0);
        ACAP_STATUS_SetObject(group_label, "age", stats);

        stats = ACAP_STATUS_Object(group_label, "idle");
        if(!stats) stats = cJSON_CreateArray();
        cJSON* maxIdleStatItem = cJSON_GetObjectItem(tracker, "maxIdle");
        cJSON_AddItemToArray(stats, cJSON_CreateNumber(maxIdleStatItem ? maxIdleStatItem->valuedouble : 0));
        while( cJSON_GetArraySize(stats) > 200 )
            cJSON_DeleteItemFromArray(stats, 0);
        ACAP_STATUS_SetObject(group_label, "idle", stats);

        stats = ACAP_STATUS_Object(group_label, "speed");
        if(!stats) stats = cJSON_CreateArray();
        cJSON* maxSpeedStatItem = cJSON_GetObjectItem(tracker, "maxSpeed");
        double speed = maxSpeedStatItem ? maxSpeedStatItem->valuedouble : 0;
        if (speed > 0) {
            cJSON_AddItemToArray(stats, cJSON_CreateNumber(speed));
            while( cJSON_GetArraySize(stats) > 200 )
                cJSON_DeleteItemFromArray(stats, 0);
            ACAP_STATUS_SetObject(group_label, "speed", stats);
        }

        stats = ACAP_STATUS_Object(group_label, "horizontal");
        if(!stats) stats = cJSON_CreateArray();
        cJSON* dxStatItem = cJSON_GetObjectItem(tracker, "dx");
        int dx = dxStatItem ? dxStatItem->valueint : 0;
        cJSON_AddItemToArray(stats, cJSON_CreateNumber(dx));
        while( cJSON_GetArraySize(stats) > 200 )
            cJSON_DeleteItemFromArray(stats, 0);
        ACAP_STATUS_SetObject(group_label, "horizontal", stats);

        stats = ACAP_STATUS_Object(group_label, "vertical");
        if(!stats) stats = cJSON_CreateArray();
        cJSON* dyStatItem = cJSON_GetObjectItem(tracker, "dy");
        int dy = dyStatItem ? dyStatItem->valueint : 0;
        cJSON_AddItemToArray(stats, cJSON_CreateNumber(dy));
        while( cJSON_GetArraySize(stats) > 200 )
            cJSON_DeleteItemFromArray(stats, 0);
        ACAP_STATUS_SetObject(group_label, "vertical", stats);
    }

	if(!publishAnomaly) return;
    g_autoptr(cJSON) anomaly = Lens_Get(lens, "anomaly");
    if (!anomaly) return;
    if (!anomaly->child) return;
    cJSON* group = NULL;
    if (is_human)
		group = cJSON_GetObjectItem(anomaly, "humans");
    if (is_vehicle)
		group = cJSON_GetObjectItem(anomaly, "vehicles");
    if (!group) return;


    // Extract area arrays for the current group
    cJSON* common = cJSON_GetObjectItem(group, "common");
    cJSON* restricted = cJSON_GetObjectItem(group, "restricted");

    cJSON* cxItem_a = cJSON_GetObjectItem(tracker, "cx");
    cJSON* cyItem_a = cJSON_GetObjectItem(tracker, "cy");
    // An object that wakes from stillness (scene maxStill) has a new birth, but came in earlier
    cJSON* entryX = cJSON_GetObjectItem(tracker, "entryX");
    cJSON* entryY = cJSON_GetObjectItem(tracker, "entryY");
    cJSON* bxItem_a = entryX ? entryX : cJSON_GetObjectItem(tracker, "bx");
    cJSON* byItem_a = entryY ? entryY : cJSON_GetObjectItem(tracker, "by");
    if (!cxItem_a || !cyItem_a || !bxItem_a || !byItem_a) return;
    int cx = cxItem_a->valueint;
    int cy = cyItem_a->valueint;
    int bx = bxItem_a->valueint;
    int by = byItem_a->valueint;

    // AREA VALIDATION

    // Check common entry/exit (use the entry position and "cx/cy" as your logic needs, typically both should match one common area)
    int found_common = 0;
    if (common && cJSON_GetArraySize(common)) {
        cJSON* item = common->child;
        while(item && !found_common) {
            int x1 = cJSON_GetObjectItem(item,"x1")->valueint;
            int x2 = cJSON_GetObjectItem(item,"x2")->valueint;
            int y1 = cJSON_GetObjectItem(item,"y1")->valueint;
            int y2 = cJSON_GetObjectItem(item,"y2")->valueint;
            if (bx > x1 && bx < x2 && by > y1 && by < y2) {
                found_common = 1;
            }
            item = item->next;
        }
        if (!found_common) {
            LOG_WARN("%s: Invalid entry", __func__);
            Fire_Anomaly();
            cJSON_AddStringToObject(tracker, "anomaly", "Invalid entry");
            return;
        }
    }

    found_common = 0;
    cJSON* activeExitCheck = cJSON_GetObjectItem(tracker, "active");
    // An object hidden because it is still has not left the view
    int left_view = activeExitCheck && activeExitCheck->type == cJSON_False &&
                    !cJSON_IsTrue(cJSON_GetObjectItem(tracker, "hidden"));
    if (common && cJSON_GetArraySize(common) && left_view) {
        cJSON* item = common->child;
        while(item && !found_common) {
            int x1 = cJSON_GetObjectItem(item,"x1")->valueint;
            int x2 = cJSON_GetObjectItem(item,"x2")->valueint;
            int y1 = cJSON_GetObjectItem(item,"y1")->valueint;
            int y2 = cJSON_GetObjectItem(item,"y2")->valueint;
            if (cx > x1 && cx < x2 && cy > y1 && cy < y2) {
                found_common = 1;
            }
            item = item->next;
        }
        if (!found_common) {
            //LOG("Invalid exit");
            Fire_Anomaly();
            cJSON_AddStringToObject(tracker, "anomaly", "Invalid exit");
            return;
        }
    }

    // Check restricted area (using "cx/cy" typically)
    int found_restricted = 0;
    if (restricted && cJSON_GetArraySize(restricted)) {
        cJSON* item = restricted->child;
        cJSON* distCheck = item ? cJSON_GetObjectItem(item, "distance") : NULL;
        if (distCheck && distCheck->valueint < 20)
            item = 0;
        while(item && !found_restricted) {
            int x1 = cJSON_GetObjectItem(item,"x1")->valueint;
            int x2 = cJSON_GetObjectItem(item,"x2")->valueint;
            int y1 = cJSON_GetObjectItem(item,"y1")->valueint;
            int y2 = cJSON_GetObjectItem(item,"y2")->valueint;
            if (cx > x1 && cx < x2 && cy > y1 && cy < y2) {
                found_restricted = 1;
            }
            item = item->next;
        }
        if (!found_restricted) {
            Fire_Anomaly();
            cJSON_AddStringToObject(tracker, "anomaly", "Restricted Area");
            return;
        }
    }

    // GET settings block for the group
    cJSON* normal = cJSON_GetObjectItem(group, "settings");
    if (!normal) return;
	char text[64];

    int maxDirections = cJSON_GetObjectItem(normal, "directions") ? cJSON_GetObjectItem(normal, "directions")->valueint : 0;
	cJSON* directionsItem = cJSON_GetObjectItem(tracker, "directions");
	int directions = directionsItem ? directionsItem->valueint : 0;
    if (maxDirections && directions > maxDirections) {
		snprintf(text, sizeof(text), "Directions: %d > %d", directions , maxDirections);
		//LOG("%s",text);
        cJSON_AddStringToObject(tracker, "anomaly", text);
        Fire_Anomaly();
        return;
    }

    float maxAge = cJSON_GetObjectItem(normal, "age") ? cJSON_GetObjectItem(normal, "age")->valuedouble : 0;
    cJSON* ageItem = cJSON_GetObjectItem(tracker, "age");
    float age = ageItem ? ageItem->valuedouble : 0;
    if (maxAge && age > maxAge) {
		snprintf(text, sizeof(text), "Age: %d>%d", (int)age , (int)maxAge);
		//LOG("%s",text);
        cJSON_AddStringToObject(tracker, "anomaly", text);
        Fire_Anomaly();
        return;
    }

    float maxIdle = cJSON_GetObjectItem(normal, "idle") ? cJSON_GetObjectItem(normal, "idle")->valuedouble : 0;
    cJSON* idleItem = cJSON_GetObjectItem(tracker, "maxIdle");
    float idle = idleItem ? idleItem->valuedouble : 0;
    if (maxIdle && idle > maxIdle) {
		snprintf(text, sizeof(text), "Idle: %d>%d", (int)idle , (int)maxIdle);
		//LOG("%s",text);
        cJSON_AddStringToObject(tracker, "anomaly", text);
        Fire_Anomaly();
        return;
    }

    float speedLimit = cJSON_GetObjectItem(normal, "maxSpeed") ? cJSON_GetObjectItem(normal, "maxSpeed")->valuedouble : 0;
    cJSON* maxSpeedItem = cJSON_GetObjectItem(tracker, "maxSpeed");
    float maxSpeed = maxSpeedItem ? maxSpeedItem->valuedouble : 0;
    if (speedLimit && maxSpeed > speedLimit) {
		snprintf(text, sizeof(text), "Speed: %d>%d", (int)maxSpeed , (int)speedLimit);
		//LOG("%s",text);
        cJSON_AddStringToObject(tracker, "anomaly", text);
        Fire_Anomaly();
        return;
    }

    // Direction checks (horizontal/vertical)
    // From the entry position, as dx/dy start over when an object wakes from stillness
    char* horizontal = cJSON_GetObjectItem(normal, "horizontal") ? cJSON_GetObjectItem(normal, "horizontal")->valuestring : NULL;
    int dx = cx - bx;
    if (horizontal && strcmp(horizontal, "Left") == 0 && dx > 0) {
		//LOG("%s",text);
        Fire_Anomaly();
        cJSON_AddStringToObject(tracker, "anomaly", "Wrong way");
        return;
    }
    if (horizontal && strcmp(horizontal, "Right") == 0 && dx < 0) {
		//LOG("%s",text);
        Fire_Anomaly();
        cJSON_AddStringToObject(tracker, "anomaly", "Wrong way");
        return;
    }

    char* vertical = cJSON_GetObjectItem(normal, "vertical") ? cJSON_GetObjectItem(normal, "vertical")->valuestring : NULL;
    int dy = cy - by;
    if (vertical && strcmp(vertical, "Up") == 0 && dy > 0) {
        //LOG("Wrong way: Down");
        Fire_Anomaly();
        cJSON_AddStringToObject(tracker, "anomaly", "Wrong way");
        return;
    }
    if (vertical && strcmp(vertical, "Down") == 0 && dy < 0) {
        //LOG("Wrong way: Up");
        Fire_Anomaly();
        cJSON_AddStringToObject(tracker, "anomaly", "Wrong way");
        return;
    }
}

/*
 * Latest tracker message per object for the web UI overlay, served by
 * GET objectdetections?trackers=1 when the browser has no MQTT WebSocket.
 * It is the set the WebSocket page builds from tracker/<serial>: the last
 * message of each id until one says active false. Tracker_Data hands each
 * message over on the main loop and the FastCGI thread prints the set, so all
 * access goes through the lock. Messages are only kept while a client has
 * polled within TRACKERS_SNAPSHOT_IDLE_US. An active object repeats its
 * message every 1.5 s (update_trackers in ObjectDetection.c), which fills the
 * set within a few seconds of the first poll; an id silent for
 * TRACKERS_SNAPSHOT_STALE_US is dropped, so a missed exit leaves no box behind.
 */
#define TRACKERS_SNAPSHOT_IDLE_US  (5 * G_USEC_PER_SEC)
#define TRACKERS_SNAPSHOT_STALE_US (5 * G_USEC_PER_SEC)
typedef struct {
    cJSON      *tracker;   /* owned */
    const char *id;        /* in tracker */
    gint64      time;      /* monotonic us it arrived */
} tracker_snapshot_t;
G_LOCK_DEFINE_STATIC(trackers_snapshot);
static tracker_snapshot_t *trackers_snapshot = NULL;   /* in the order the ids arrived */
static int    trackers_snapshot_count = 0;
static int    trackers_snapshot_size = 0;
static gint64 trackers_snapshot_polled = 0;            /* monotonic us of last poll */

/* Call with the lock held */
static void Trackers_Snapshot_Remove(int i) {
    cJSON_Delete(trackers_snapshot[i].tracker);
    trackers_snapshot_count--;
    memmove(&trackers_snapshot[i], &trackers_snapshot[i + 1],
            (size_t)(trackers_snapshot_count - i) * sizeof(tracker_snapshot_t));
}

/* Takes ownership of tracker: keeps it as its id's latest message, or frees it */
static void Trackers_Snapshot_Keep(cJSON *tracker) {
    gint64 now = g_get_monotonic_time();
    cJSON *idItem = cJSON_GetObjectItem(tracker, "id");
    const char *id = cJSON_IsString(idItem) ? idItem->valuestring : NULL;
    int active = cJSON_IsTrue(cJSON_GetObjectItem(tracker, "active"));

    G_LOCK(trackers_snapshot);
    gboolean wanted = trackers_snapshot_polled &&
                      (now - trackers_snapshot_polled) < TRACKERS_SNAPSHOT_IDLE_US;
    if (!wanted) {
        while (trackers_snapshot_count)
            Trackers_Snapshot_Remove(trackers_snapshot_count - 1);
        free(trackers_snapshot);
        trackers_snapshot = NULL;
        trackers_snapshot_size = 0;
    } else if (id) {
        int i = 0;
        while (i < trackers_snapshot_count && strcmp(trackers_snapshot[i].id, id) != 0)
            i++;
        if (!active) {
            if (i < trackers_snapshot_count)
                Trackers_Snapshot_Remove(i);
        } else {
            if (i == trackers_snapshot_size) {
                int size = trackers_snapshot_size ? 2 * trackers_snapshot_size : 16;
                tracker_snapshot_t *grown = realloc(trackers_snapshot, (size_t)size * sizeof(tracker_snapshot_t));
                if (grown) {
                    trackers_snapshot = grown;
                    trackers_snapshot_size = size;
                }
            }
            if (i < trackers_snapshot_size) {   /* else out of memory: the message is dropped */
                if (i < trackers_snapshot_count)
                    cJSON_Delete(trackers_snapshot[i].tracker);
                else
                    trackers_snapshot_count++;
                trackers_snapshot[i].tracker = tracker;
                trackers_snapshot[i].id = id;
                trackers_snapshot[i].time = now;
                tracker = NULL;
            }
        }
    }
    G_UNLOCK(trackers_snapshot);
    cJSON_Delete(tracker);
}

/* {"list":[...]}: each object's latest tracker message from the lens (lens N is
 * "lens": N-1, a message without "lens" is lens 1). Caller frees with cJSON_free. */
static char* Trackers_Snapshot_Print(int lens) {
    gint64 now = g_get_monotonic_time();
    cJSON *body = cJSON_CreateObject();
    cJSON *list = cJSON_AddArrayToObject(body, "list");
    if (!list) {
        cJSON_Delete(body);
        return NULL;
    }
    G_LOCK(trackers_snapshot);
    trackers_snapshot_polled = now;
    int i = 0;
    while (i < trackers_snapshot_count) {
        if (now - trackers_snapshot[i].time > TRACKERS_SNAPSHOT_STALE_US) {
            Trackers_Snapshot_Remove(i);
            continue;
        }
        if (Lens_Of_Payload(trackers_snapshot[i].tracker) == lens)
            cJSON_AddItemReferenceToArray(list, trackers_snapshot[i].tracker);
        i++;
    }
    /* Printed under the lock: the references point into the kept messages */
    char *json = cJSON_PrintUnformatted(body);
    G_UNLOCK(trackers_snapshot);
    cJSON_Delete(body);   /* frees the references, not the messages */
    return json;
}

void Tracker_Data(cJSON *tracker, int timer) {
    if (!tracker) return;
    char topic[128];

	Check_Anomaly( tracker );

    if (publishPath && !timer && tracker)
		Stitch_Path(ProcessPaths(tracker));

    cJSON_DeleteItemFromObject(tracker, "birthDwell");
    cJSON_DeleteItemFromObject(tracker, "classConfidence");
    cJSON_DeleteItemFromObject(tracker, "previousTimestamp");
    cJSON_DeleteItemFromObject(tracker, "maxIdle");
    cJSON_DeleteItemFromObject(tracker, "hidden");
    cJSON_DeleteItemFromObject(tracker, "resumed");
    cJSON_DeleteItemFromObject(tracker, "entryX");
    cJSON_DeleteItemFromObject(tracker, "entryY");

    if (publishTracker) {
        snprintf(topic, sizeof(topic), "tracker/%s", ACAP_DEVICE_Prop("serial"));
        MQTT_Publish_JSON(topic, tracker, 0, 0);
    }

    int lens = Lens_Of_Payload(tracker);
    if (publishGeospace && GeoSpace_Active(lens)) {
        cJSON* geoCx = cJSON_GetObjectItem(tracker, "cx");
        cJSON* geoCy = cJSON_GetObjectItem(tracker, "cy");
        if (!geoCx || !geoCy) goto skip_geospace;
        double lat = 0, lon = 0;
        cJSON* geoActive = cJSON_GetObjectItem(tracker, "active");
        int is_active = geoActive && cJSON_IsTrue(geoActive);
        int geo_ok = GeoSpace_transform(lens, geoCx->valueint, geoCy->valueint, &lat, &lon);
        // Publish if transform succeeded (active objects) OR always when object leaves (to clean up map markers)
        if (geo_ok || !is_active) {
            cJSON* geospaceObject = cJSON_CreateObject();
            cJSON* geoId = cJSON_GetObjectItem(tracker, "id");
            if (geoId && geoId->valuestring) cJSON_AddStringToObject(geospaceObject, "id", geoId->valuestring);
            Lens_Add_To_Payload(geospaceObject, lens);
            if (geoActive) cJSON_AddItemToObject(geospaceObject, "active", cJSON_Duplicate(geoActive, 1));
            if (geo_ok) {
                cJSON_AddNumberToObject(geospaceObject, "lat", round(lat * 1e6) / 1e6);
                cJSON_AddNumberToObject(geospaceObject, "lon", round(lon * 1e6) / 1e6);
                cJSON* geoClass = cJSON_GetObjectItem(tracker, "class");
                if (geoClass && geoClass->valuestring)
                    cJSON_AddStringToObject(geospaceObject, "class", geoClass->valuestring);
                cJSON* geoAge = cJSON_GetObjectItem(tracker, "age");
                cJSON* geoIdle = cJSON_GetObjectItem(tracker, "idle");
                cJSON* geoConfidence = cJSON_GetObjectItem(tracker, "confidence");
                cJSON* geoMaxConfidence = cJSON_GetObjectItem(tracker, "maxConfidence");
                cJSON* geoDistance = cJSON_GetObjectItem(tracker, "distance");
                if (geoAge) cJSON_AddNumberToObject(geospaceObject, "age", geoAge->valuedouble);
                if (geoIdle) cJSON_AddNumberToObject(geospaceObject, "idle", geoIdle->valuedouble);
                if (geoConfidence) cJSON_AddNumberToObject(geospaceObject, "confidence", geoConfidence->valuedouble);
                if (geoMaxConfidence) cJSON_AddNumberToObject(geospaceObject, "maxConfidence", geoMaxConfidence->valuedouble);
                if (geoDistance) cJSON_AddNumberToObject(geospaceObject, "distance", geoDistance->valuedouble);
            }
            snprintf(topic, sizeof(topic), "geospace/%s", ACAP_DEVICE_Prop("serial"));
            MQTT_Publish_JSON(topic, geospaceObject, 0, 0);
            cJSON_Delete(geospaceObject);
        }
    }
    skip_geospace:

    Trackers_Snapshot_Keep(tracker);   /* takes tracker; nothing may use it after this */
}

/*
 * The last published paths for the web UI, served by
 * GET objectdetections?paths=<seq>&boot=<boot> when the browser has no MQTT
 * WebSocket. Publish_Path keeps each one printed, numbered from 1. A poll gets
 * the paths after the seq it has seen ("all":false), or every kept path
 * ("all":true) when it cannot carry on from that seq: -1 for a first poll, a
 * gap longer than the kept paths, or a seq from before an app restart. Seqs
 * restart at 1 with the app, so a poll sends back the boot of the response it
 * got its seq from, and another boot means another run of the app.
 * Publish_Path writes on the main loop and the FastCGI thread reads, under
 * the lock. Each lens keeps its own paths and seqs, polled with its lens;
 * a path of lens N has "lens": N-1, and a path without "lens" is lens 1.
 */
#define RECENT_PATHS_MAX 10   /* per lens */
G_LOCK_DEFINE_STATIC(recent_paths);
static char  *recent_paths[LENS_MAX + 1][RECENT_PATHS_MAX];   /* path seq s at (s - 1) % RECENT_PATHS_MAX, owned */
static gint64 recent_paths_seq[LENS_MAX + 1];                 /* seq of the lens's newest path; 0 = none yet */
static gint64 recent_paths_boot = 0;             /* this run of the app: wall clock in us at the first poll */

static void Recent_Paths_Add(cJSON *path) {
    int lens = Lens_Of_Payload(path);
    if (lens < 1 || lens > LENS_MAX)
        return;
    char *json = cJSON_PrintUnformatted(path);
    if (!json)
        return;
    G_LOCK(recent_paths);
    char **slot = &recent_paths[lens][recent_paths_seq[lens] % RECENT_PATHS_MAX];
    char *old = *slot;
    *slot = json;
    recent_paths_seq[lens]++;
    G_UNLOCK(recent_paths);
    cJSON_free(old);
}

/* {"boot":B,"seq":N,"all":bool,"list":[...]}: the lens's kept paths after since,
 * where since is a seq from a response with this boot and lens. Caller frees. */
static char* Recent_Paths_Print(int lens, gint64 since, gint64 boot) {
    if (lens < 1 || lens > LENS_MAX)
        return NULL;
    char **kept = recent_paths[lens];
    G_LOCK(recent_paths);
    if (!recent_paths_boot)
        recent_paths_boot = g_get_real_time();
    gint64 newest = recent_paths_seq[lens];
    gint64 oldest = newest > RECENT_PATHS_MAX ? newest - RECENT_PATHS_MAX + 1 : 1;
    gboolean all = boot != recent_paths_boot || since < oldest - 1 || since > newest;
    gint64 from = all ? oldest : since + 1;
    size_t length = 128;   /* the wrapper: two 20-digit numbers and the rest */
    for (gint64 s = from; s <= newest; s++)
        length += strlen(kept[(s - 1) % RECENT_PATHS_MAX]) + 1;
    char *body = malloc(length);
    if (body) {
        size_t n = (size_t)snprintf(body, length,
                                    "{\"boot\":%" G_GINT64_FORMAT ",\"seq\":%" G_GINT64_FORMAT ",\"all\":%s,\"list\":[",
                                    recent_paths_boot, newest, all ? "true" : "false");
        for (gint64 s = from; s <= newest; s++) {
            const char *json = kept[(s - 1) % RECENT_PATHS_MAX];
            size_t size = strlen(json);
            if (s > from)
                body[n++] = ',';
            memcpy(body + n, json, size);
            n += size;
        }
        memcpy(body + n, "]}", 3);
    }
    G_UNLOCK(recent_paths);
    return body;
}

void Publish_Path( cJSON* path ){
	if( !path ) return;
	// Discard paths with fewer than 3 sampled positions
	cJSON* pathArray = cJSON_GetObjectItem(path, "path");
	if( !pathArray || cJSON_GetArraySize(pathArray) < 3 ) {
		cJSON_Delete(path);
		return;
	}
	// Strip internal 't' timestamps from path points and the path's classConfidence, hidden and
	// resumed (used for stitching, not needed in published data)
	for (cJSON* pt = pathArray->child; pt != NULL; pt = pt->next)
		cJSON_DeleteItemFromObject(pt, "t");
	cJSON_DeleteItemFromObject(path, "classConfidence");
	cJSON_DeleteItemFromObject(path, "hidden");
	cJSON_DeleteItemFromObject(path, "resumed");
    char topic[128];
	snprintf(topic, sizeof(topic), "path/%s", ACAP_DEVICE_Prop("serial"));
	MQTT_Publish_JSON(topic, path, 0, 0);
	Recent_Paths_Add(path);

    cJSON* statusPaths = ACAP_STATUS_Object("detections", "paths");
	if (statusPaths) {
		cJSON_AddItemToArray(statusPaths, cJSON_Duplicate(path, 1));
		while (cJSON_GetArraySize(statusPaths) > 10)
			cJSON_DeleteItemFromArray(statusPaths, 0);
	}
	cJSON_Delete(path);
}

/* ── Occupancy helpers ────────────────────────────────────────────── */

/*
 * Standard ray-casting point-in-polygon test.
 * Coordinates are in the 0-1000 canvas space used by the detection pipeline.
 */
static int point_in_polygon(int px, int py, int* xs, int* ys, int n) {
    int inside = 0;
    for (int i = 0, j = n - 1; i < n; j = i++) {
        int xi = xs[i], yi = ys[i];
        int xj = xs[j], yj = ys[j];
        if (((yi > py) != (yj > py)) &&
            (px < (xj - xi) * (py - yi) / (yj - yi) + xi))
            inside = !inside;
    }
    return inside;
}

/*
 * Build a raw per-label counter from the tracker list.
 * Only labels with a non-zero count are present in the result.
 * If poly_n >= 3, only detections whose COG is inside the polygon are counted.
 */
static cJSON* build_raw_counter(cJSON* list, cJSON* labels,
                                int stationary, int moving,
                                double ageThreshold, double idleThreshold,
                                int* poly_x, int* poly_y, int poly_n) {
    cJSON* counter = cJSON_CreateObject();

    int listSize = cJSON_GetArraySize(list);
    for (int i = 0; i < listSize; i++) {
        cJSON* det = cJSON_GetArrayItem(list, i);
        if (!det) continue;
        cJSON* clsItem  = cJSON_GetObjectItem(det, "class");
        cJSON* ageItem  = cJSON_GetObjectItem(det, "age");
        cJSON* idleItem = cJSON_GetObjectItem(det, "idle");
        cJSON* cxItem   = cJSON_GetObjectItem(det, "cx");
        cJSON* cyItem   = cJSON_GetObjectItem(det, "cy");
        if (!clsItem || !clsItem->valuestring || !ageItem || !idleItem) continue;

        /* Only count labels in the allowed set (labels is a JSON array) */
        if (labels) {
            int found = 0;
            for (cJSON* lbl = labels->child; lbl; lbl = lbl->next)
                if (lbl->valuestring && strcmp(lbl->valuestring, clsItem->valuestring) == 0)
                    { found = 1; break; }
            if (!found) continue;
        }

        /* Polygon filter (COG must be inside) */
        if (poly_n >= 3) {
            if (!cxItem || !cyItem) continue;
            if (!point_in_polygon(cxItem->valueint, cyItem->valueint,
                                  poly_x, poly_y, poly_n))
                continue;
        }

        double age  = ageItem->valuedouble;
        double idle = idleItem->valuedouble;
        int is_moving     = (age >= ageThreshold) && (idle < idleThreshold);
        int is_stationary = (age >= ageThreshold) && (idle >= idleThreshold);
        if (!((moving && is_moving) || (stationary && is_stationary)))
            continue;

        cJSON* curr = cJSON_GetObjectItem(counter, clsItem->valuestring);
        if (curr)
            curr->valuedouble += 1.0;
        else
            cJSON_AddNumberToObject(counter, clsItem->valuestring, 1.0);
    }
    return counter;
}

/*
 * Merge ever-seen labels into `raw` (adding them at 0 if absent) and
 * record any newly non-zero labels into `*p_seen`.
 * `*p_seen` is created lazily if NULL.
 */
static void merge_with_seen(cJSON* raw, cJSON** p_seen) {
    if (!*p_seen) *p_seen = cJSON_CreateObject();

    /* Record newly non-zero labels */
    for (cJSON* item = raw->child; item; item = item->next)
        if (item->valuedouble > 0 && !cJSON_GetObjectItem(*p_seen, item->string))
            cJSON_AddTrueToObject(*p_seen, item->string);

    /* Add previously-seen labels at 0 if missing from raw */
    for (cJSON* lbl = (*p_seen)->child; lbl; lbl = lbl->next)
        if (!cJSON_GetObjectItem(raw, lbl->string))
            cJSON_AddNumberToObject(raw, lbl->string, 0.0);
}

/*
 * Hold-down debounce logic shared by areas and the whole-frame fallback.
 *
 * Increases are published immediately.
 * Decreases are held for `holdTime` seconds before publishing.
 * If counts recover within holdTime the pending decrease is cancelled.
 *
 * Returns a pointer to the counter that should be published, or NULL.
 * The returned pointer is `*p_last` (owned by the caller state).
 */
static cJSON* apply_hold_down(cJSON* raw, double now, double holdTime,
                               cJSON** p_last, cJSON** p_pending, double* p_due) {
    int has_increase = 0, has_decrease = 0;

    if (*p_last) {
        for (cJSON* item = raw->child; item; item = item->next) {
            cJSON* prev = cJSON_GetObjectItem(*p_last, item->string);
            double pv = prev ? prev->valuedouble : 0.0;
            if (item->valuedouble > pv) has_increase = 1;
            if (item->valuedouble < pv) has_decrease = 1;
        }
    } else {
        for (cJSON* item = raw->child; item; item = item->next)
            if (item->valuedouble > 0) { has_increase = 1; break; }
    }

    if (has_increase) {
        /* Immediate publish — cancel any pending decrease */
        if (*p_pending) { cJSON_Delete(*p_pending); *p_pending = NULL; }
        if (*p_last) cJSON_Delete(*p_last);
        *p_last = cJSON_Duplicate(raw, 1);
        return *p_last;
    }

    if (!has_decrease) {
        /* Nothing changed vs last_published.
         * If a pending decrease was armed but raw has fully recovered, cancel it. */
        if (*p_pending && *p_last) {
            int recovered = 1;
            for (cJSON* item = raw->child; item; item = item->next) {
                cJSON* prev = cJSON_GetObjectItem(*p_last, item->string);
                if (item->valuedouble < (prev ? prev->valuedouble : 0.0))
                    { recovered = 0; break; }
            }
            if (recovered) { cJSON_Delete(*p_pending); *p_pending = NULL; }
        }
        /* Check if a previously armed pending has matured */
        if (*p_pending && now >= *p_due) {
            if (*p_last) cJSON_Delete(*p_last);
            *p_last = *p_pending;
            *p_pending = NULL;
            return *p_last;
        }
        return NULL;
    }

    /* Pure decrease (or decrease with no increase) — arm / refresh hold-down */
    if (*p_pending) {
        cJSON_Delete(*p_pending);           /* refresh to latest raw */
        *p_pending = cJSON_Duplicate(raw, 1);
        /* intentionally keep original *p_due (don't reset the timer) */
    } else {
        *p_pending = cJSON_Duplicate(raw, 1);
        *p_due = now + holdTime;
    }

    /* Check if the pending decrease has now matured */
    if (now >= *p_due) {
        if (*p_last) cJSON_Delete(*p_last);
        *p_last = *p_pending;
        *p_pending = NULL;
        return *p_last;
    }

    return NULL;
}

/* Forward declaration — needed by periodic_occupancy_cb */
static void publish_occupancy(const char* area_name, cJSON* counter, double now, int lens);

/* Status key of a lens's whole-frame counter: "counter" for lens 1, "counter_N" for lens N */
static void fallback_status_key(int lens, char* key, size_t size) {
    if (lens > 1)
        snprintf(key, size, "counter_%d", lens);
    else
        snprintf(key, size, "counter");
}

/*
 * GLib timer callback: fires every g_occ_interval_sec seconds in periodic mode.
 * Computes per-label average (1 decimal precision) from accumulated samples and publishes.
 * Areas accumulate their own samples; the whole frame of a lens without areas accumulates
 * in its fallback.
 */
static gboolean periodic_occupancy_cb(gpointer user_data) {
    (void)user_data;
    ACAP_Settings_Lock();
    double now = ACAP_DEVICE_Timestamp();

    for (int i = 0; i < g_area_count; i++) {
        OccupancyArea* a = &g_areas[i];
        if (!a->active || a->counter.acc_count <= 0) continue;

        cJSON* avg  = cJSON_CreateObject();
        cJSON* item = NULL;
        cJSON_ArrayForEach(item, a->counter.acc_sum) {
            double val = round(item->valuedouble / a->counter.acc_count * 10.0) / 10.0;
            cJSON_AddNumberToObject(avg, item->string, val);
        }
        publish_occupancy(a->name, avg, now, a->lens);

        char status_key[80];
        snprintf(status_key, sizeof(status_key), "area_%d", a->id);
        cJSON* entry = cJSON_CreateObject();
        cJSON_AddStringToObject(entry, "name", a->name);
        cJSON_AddItemToObject(entry, "counter", cJSON_Duplicate(avg, 1));
        ACAP_STATUS_SetObject("occupancy", status_key, entry);
        cJSON_Delete(entry);
        cJSON_Delete(avg);

        cJSON_Delete(a->counter.acc_sum);
        a->counter.acc_sum   = cJSON_CreateObject();
        a->counter.acc_count = 0;
    }

    for (int lens = 1; lens <= LENS_MAX; lens++) {
        OccupancyCounter* fb = &g_fallback[lens];
        if (fb->acc_count <= 0 || !fb->acc_sum) continue;

        cJSON* avg  = cJSON_CreateObject();
        cJSON* item = NULL;
        cJSON_ArrayForEach(item, fb->acc_sum) {
            double val = round(item->valuedouble / fb->acc_count * 10.0) / 10.0;
            cJSON_AddNumberToObject(avg, item->string, val);
        }
        publish_occupancy(NULL, avg, now, lens);
        char status_key[24];
        fallback_status_key(lens, status_key, sizeof(status_key));
        ACAP_STATUS_SetObject("occupancy", status_key, avg);
        cJSON_Delete(avg);

        cJSON_Delete(fb->acc_sum);
        fb->acc_sum   = cJSON_CreateObject();
        fb->acc_count = 0;
    }
    ACAP_Settings_Unlock();
    return G_SOURCE_CONTINUE;
}

/* Keep the last published counts and their labels across reconfiguration so
 * the next sample can still publish decreases to zero on the same topic. */
static void occupancy_reset_window(OccupancyCounter* counter) {
    cJSON_Delete(counter->pending);
    counter->pending = NULL;
    cJSON_Delete(counter->acc_sum);
    counter->acc_sum = NULL;
    counter->acc_count = 0;
}

/* Called under the settings lock at startup and after an occupancy edit. */
static void Occupancy_Load_Areas(void) {
    cJSON* settings = ACAP_Get_Config("settings");
    cJSON* occupancy = cJSON_GetObjectItem(settings, "occupancy");
    cJSON* options = cJSON_Duplicate(occupancy, 1);
    cJSON_DeleteItemFromObject(options, "areas");
    int options_changed = !cJSON_Compare(options, g_occ_options, 1);
    cJSON_Delete(g_occ_options);
    g_occ_options = options;

    OccupancyArea old[MAX_AREAS];
    int old_count = g_area_count;
    memcpy(old, g_areas, old_count * sizeof(*old));
    g_area_count = 0;
    int previous_interval = g_occ_interval_sec;
    g_occ_periodic = 0;

    /* Read publish mode before processing areas */
    {
        cJSON* modeItem     = cJSON_GetObjectItem(occupancy, "publishMode");
        cJSON* intervalItem = cJSON_GetObjectItem(occupancy, "periodicInterval");
        const char* mode    = (modeItem && modeItem->valuestring) ? modeItem->valuestring : "on_change";
        int interval_min    = (intervalItem && cJSON_IsNumber(intervalItem)) ? intervalItem->valueint : 5;
        if (interval_min < 1) interval_min = 1;
        g_occ_periodic     = (strcmp(mode, "periodic") == 0) ? 1 : 0;
        g_occ_interval_sec = interval_min * 60;
    }

    cJSON* areas = cJSON_GetObjectItem(occupancy, "areas");
    unsigned area_lenses = 0;
    int n = cJSON_IsArray(areas) ? cJSON_GetArraySize(areas) : 0;
    if (n > MAX_AREAS) n = MAX_AREAS;

    for (int i = 0; i < n; i++) {
        cJSON* area = cJSON_GetArrayItem(areas, i);
        if (!area) continue;
        cJSON* activeItem = cJSON_GetObjectItem(area, "active");
        if (activeItem && !cJSON_IsTrue(activeItem)) continue;
        /* Areas saved before multilens support were drawn on lens 1 */
        cJSON* lensItem = cJSON_GetObjectItem(area, "lens");
        int lens = cJSON_IsNumber(lensItem) ? lensItem->valueint : 1;
        if (!Lens_Valid(lens)) continue;

        OccupancyArea* a = &g_areas[g_area_count];
        memset(a, 0, sizeof(OccupancyArea));

        cJSON* idItem   = cJSON_GetObjectItem(area, "id");
        cJSON* nameItem = cJSON_GetObjectItem(area, "name");
        a->id     = idItem ? idItem->valueint : (i + 1);
        a->lens   = lens;
        a->active = 1;
        if (nameItem && nameItem->valuestring)
            snprintf(a->name, sizeof(a->name), "%s", nameItem->valuestring);
        else
            snprintf(a->name, sizeof(a->name), "Area%d", a->id);

        cJSON* polygon = cJSON_GetObjectItem(area, "polygon");
        if (polygon && cJSON_IsArray(polygon)) {
            int pn = cJSON_GetArraySize(polygon);
            if (pn > MAX_POLY_VERTICES) pn = MAX_POLY_VERTICES;
            for (int j = 0; j < pn; j++) {
                cJSON* pt = cJSON_GetArrayItem(polygon, j);
                if (!pt) continue;
                cJSON* xItem = cJSON_GetObjectItem(pt, "x");
                cJSON* yItem = cJSON_GetObjectItem(pt, "y");
                a->poly_x[j] = xItem ? xItem->valueint : 0;
                a->poly_y[j] = yItem ? yItem->valueint : 0;
            }
            a->polygon_count = pn;
        }
        area_lenses |= 1U << lens;
        for (int j = 0; j < old_count; ++j) {
            OccupancyArea* prior = &old[j];
            if (prior->id != a->id || prior->lens != lens || strcmp(prior->name, a->name)) continue;
            a->counter = prior->counter;
            memset(&prior->counter, 0, sizeof(prior->counter));
            if (options_changed || prior->polygon_count != a->polygon_count ||
                memcmp(prior->poly_x, a->poly_x, sizeof(a->poly_x)) ||
                memcmp(prior->poly_y, a->poly_y, sizeof(a->poly_y)))
                occupancy_reset_window(&a->counter);
            break;
        }
        g_area_count++;
    }
    for (int j = 0; j < old_count; ++j) {
        OccupancyCounter* counter = &old[j].counter;
        occupancy_reset_window(counter);
        cJSON_Delete(counter->seen);
        cJSON_Delete(counter->last);
    }
    for (int lens = 1; lens <= LENS_MAX; ++lens) {
        if (options_changed || (area_lenses & (1U << lens)))
            occupancy_reset_window(&g_fallback[lens]);
    }

    if (g_periodic_timer_id && (!g_occ_periodic || previous_interval != g_occ_interval_sec)) {
        g_source_remove(g_periodic_timer_id);
        g_periodic_timer_id = 0;
    }
    if (g_occ_periodic && !g_periodic_timer_id)
        g_periodic_timer_id = g_timeout_add_seconds(g_occ_interval_sec, periodic_occupancy_cb, NULL);

    LOG_TRACE("Occupancy: loaded %d active area(s), mode=%s, interval=%ds\n",
              g_area_count, g_occ_periodic ? "periodic" : "on_change", g_occ_interval_sec);
}

/*
 * Publish an occupancy counter for one area (or the whole-frame fallback).
 * area_name == NULL means whole-frame fallback → topic: occupancy/<serial>
 * area_name != NULL                             → topic: occupancy/<serial>/<area>
 */
static void publish_occupancy(const char* area_name, cJSON* counter, double now, int lens) {
    char topic[256];
    cJSON* payload = cJSON_CreateObject();
    if (area_name)
        cJSON_AddStringToObject(payload, "area", area_name);
    Lens_Add_To_Payload(payload, lens);
    cJSON_AddItemToObject(payload, "occupancy", cJSON_Duplicate(counter, 1));
    cJSON_AddNumberToObject(payload, "timestamp", now);
    if (area_name)
        snprintf(topic, sizeof(topic), "occupancy/%s/%s",
                 ACAP_DEVICE_Prop("serial"), area_name);
    else
        snprintf(topic, sizeof(topic), "occupancy/%s",
                 ACAP_DEVICE_Prop("serial"));
    MQTT_Publish_JSON(topic, payload, 0, 0);
    cJSON_Delete(payload);
}

/*
 * Main occupancy processing — called each detection cycle of a lens, with
 * that lens's list. Only the lens's own areas count it; a lens with no areas
 * counts its whole frame.
 * On-change mode: publish immediately when a counter changes (with hold-down debounce).
 * Periodic mode:  accumulate raw samples each cycle; timer callback publishes averages.
 */
static void ProcessOccupancy(cJSON* list, int lens) {
    if (!Lens_Valid(lens)) return;
    cJSON* settings = ACAP_Get_Config("settings");
    if (!settings) return;
    cJSON* occ = cJSON_GetObjectItem(settings, "occupancy");
    if (!occ) return;

    int    stationary    = cJSON_IsTrue(cJSON_GetObjectItem(occ, "stationary"));
    int    moving        = cJSON_IsTrue(cJSON_GetObjectItem(occ, "moving"));
    double ageThreshold  = cJSON_GetObjectItem(occ, "ageThreshold")
                           ? cJSON_GetObjectItem(occ, "ageThreshold")->valuedouble : 2.0;
    double idleThreshold = cJSON_GetObjectItem(occ, "idleThreshold")
                           ? cJSON_GetObjectItem(occ, "idleThreshold")->valuedouble : 3.0;
    double holdTime      = cJSON_GetObjectItem(occ, "holdTime")
                           ? cJSON_GetObjectItem(occ, "holdTime")->valuedouble : 3.0;

    double now = ACAP_DEVICE_Timestamp();

    cJSON* labels = ObjectDetection_Labels();   /* caller must cJSON_Delete */

    int lens_areas = 0;
    for (int i = 0; i < g_area_count; i++)
        if (g_areas[i].active && g_areas[i].lens == lens)
            lens_areas++;

    if (lens_areas > 0) {
        /* ── Multi-area mode ── */
        for (int i = 0; i < g_area_count; i++) {
            OccupancyArea* a = &g_areas[i];
            if (!a->active || a->lens != lens) continue;

            cJSON* raw = build_raw_counter(list, labels,
                                           stationary, moving,
                                           ageThreshold, idleThreshold,
                                           a->poly_x, a->poly_y, a->polygon_count);
            merge_with_seen(raw, &a->counter.seen);

            if (g_occ_periodic) {
                /* Accumulate raw sample for periodic averaging */
                if (!a->counter.acc_sum) a->counter.acc_sum = cJSON_CreateObject();
                cJSON* item = NULL;
                cJSON_ArrayForEach(item, raw) {
                    cJSON* existing = cJSON_GetObjectItem(a->counter.acc_sum, item->string);
                    if (existing)
                        existing->valuedouble += item->valuedouble;
                    else
                        cJSON_AddNumberToObject(a->counter.acc_sum, item->string, item->valuedouble);
                }
                a->counter.acc_count++;
                /* Keep status up to date with live raw counter for UI display */
                char status_key[80];
                snprintf(status_key, sizeof(status_key), "area_%d", a->id);
                cJSON* entry = cJSON_CreateObject();
                cJSON_AddStringToObject(entry, "name", a->name);
                cJSON_AddItemToObject(entry, "counter", cJSON_Duplicate(raw, 1));
                ACAP_STATUS_SetObject("occupancy", status_key, entry);
                cJSON_Delete(entry);
                cJSON_Delete(raw);
            } else {
                cJSON* to_publish = apply_hold_down(raw, now, holdTime,
                                                    &a->counter.last,
                                                    &a->counter.pending,
                                                    &a->counter.due);
                cJSON_Delete(raw);
                if (to_publish) {
                    publish_occupancy(a->name, to_publish, now, lens);
                    char status_key[80];
                    snprintf(status_key, sizeof(status_key), "area_%d", a->id);
                    cJSON* entry = cJSON_CreateObject();
                    cJSON_AddStringToObject(entry, "name", a->name);
                    cJSON_AddItemToObject(entry, "counter", cJSON_Duplicate(to_publish, 1));
                    ACAP_STATUS_SetObject("occupancy", status_key, entry);
                    cJSON_Delete(entry);
                }
            }
        }
    } else {
        /* ── Whole-frame fallback mode ── */
        OccupancyCounter* fb = &g_fallback[lens];
        char status_key[24];
        fallback_status_key(lens, status_key, sizeof(status_key));
        cJSON* raw = build_raw_counter(list, labels,
                                       stationary, moving,
                                       ageThreshold, idleThreshold,
                                       NULL, NULL, 0);
        merge_with_seen(raw, &fb->seen);

        if (g_occ_periodic) {
            /* Accumulate raw sample for periodic averaging */
            if (!fb->acc_sum) fb->acc_sum = cJSON_CreateObject();
            cJSON* item = NULL;
            cJSON_ArrayForEach(item, raw) {
                cJSON* existing = cJSON_GetObjectItem(fb->acc_sum, item->string);
                if (existing)
                    existing->valuedouble += item->valuedouble;
                else
                    cJSON_AddNumberToObject(fb->acc_sum, item->string, item->valuedouble);
            }
            fb->acc_count++;
            /* Keep status up to date with live raw counter for UI display */
            ACAP_STATUS_SetObject("occupancy", status_key, raw);
            cJSON_Delete(raw);
        } else {
            cJSON* to_publish = apply_hold_down(raw, now, holdTime,
                                                &fb->last,
                                                &fb->pending,
                                                &fb->due);
            cJSON_Delete(raw);
            if (to_publish) {
                publish_occupancy(NULL, to_publish, now, lens);
                ACAP_STATUS_SetObject("occupancy", status_key, to_publish);
            }
        }
    }

    if (labels) cJSON_Delete(labels);
}

/* Per lens: whether its last list was empty, so only one empty list is published */
static int lasty_detections_was_empty[LENS_MAX + 1];

/*
 * Latest detection list per lens for the web UI overlay, served by
 * GET objectdetections?list=1&lens=N when the browser has no MQTT WebSocket.
 * Detections_Data hands each list over on the main loop (ObjectDetection
 * dispatches its callbacks there), and the FastCGI thread prints it, so all
 * access goes through the lock. The list is kept, not printed, per frame:
 * only a poll pays for the JSON. A lens's lists are only kept while a client
 * has polled that lens within DETECTIONS_SNAPSHOT_IDLE_US.
 */
#define DETECTIONS_SNAPSHOT_IDLE_US (5 * G_USEC_PER_SEC)
G_LOCK_DEFINE_STATIC(detections_snapshot);
static cJSON *detections_snapshot[LENS_MAX + 1];         /* latest list, owned */
static gint64 detections_snapshot_time[LENS_MAX + 1];    /* monotonic us */
static gint64 detections_snapshot_polled[LENS_MAX + 1];  /* monotonic us of last poll */

/* Takes ownership of list: keeps it as the lens's snapshot, or frees it when no one polls */
static void Detections_Snapshot_Keep(cJSON *list, int lens) {
    if (!Lens_Valid(lens)) {
        cJSON_Delete(list);
        return;
    }
    gint64 now = g_get_monotonic_time();
    G_LOCK(detections_snapshot);
    gboolean wanted = detections_snapshot_polled[lens] &&
                      (now - detections_snapshot_polled[lens]) < DETECTIONS_SNAPSHOT_IDLE_US;
    cJSON *old = detections_snapshot[lens];
    detections_snapshot[lens] = wanted ? list : NULL;
    detections_snapshot_time[lens] = wanted ? now : 0;
    G_UNLOCK(detections_snapshot);
    cJSON_Delete(old);
    if (!wanted)
        cJSON_Delete(list);
}

void Detections_Data(cJSON *list, int lens) {
    char topic[128];
    if (!Lens_Valid(lens)) lens = 1;
    if (publishDetections) {
        if (cJSON_GetArraySize(list) > 0 || !lasty_detections_was_empty[lens]) {
            snprintf(topic, sizeof(topic), "detections/%s", ACAP_DEVICE_Prop("serial"));
            cJSON* payload = cJSON_CreateObject();
            Lens_Add_To_Payload(payload, lens);
            cJSON_AddItemReferenceToObject(payload, "list", list);
            MQTT_Publish_JSON(topic, payload, 0, 0);
            cJSON_Delete(payload);
        }
    }
    lasty_detections_was_empty[lens] = cJSON_GetArraySize(list) == 0;

    ACAP_Settings_Lock();
    if (publishOccupancy)
        ProcessOccupancy(list, lens);
    ACAP_Settings_Unlock();

    Detections_Snapshot_Keep(list, lens);   /* takes list; nothing may use it after this */
}

static int event_enabled(const char* topic) {
    cJSON* settings = ACAP_Get_Config("settings");
    cJSON* publish = cJSON_GetObjectItem(settings, "publish");
    if (!cJSON_IsTrue(cJSON_GetObjectItem(publish, "events"))) return 0;
    cJSON* filter = NULL;
    cJSON_ArrayForEach(filter, cJSON_GetObjectItem(settings, "eventTopics")) {
        cJSON* enabled = cJSON_GetObjectItem(filter, "enabled");
        cJSON* match = cJSON_GetObjectItem(filter, "topic");
        if (cJSON_IsFalse(enabled) && cJSON_IsString(match) && strstr(topic, match->valuestring))
            return 0;
    }
    return 1;
}

void Event_Callback(cJSON *event, void* userdata) {
    cJSON* eventTopic = cJSON_DetachItemFromObject(event, "event");
    if (!cJSON_IsString(eventTopic)) {
        cJSON_Delete(eventTopic);
        return;
    }

    int ignore = 0;
    if (!ignore && strstr(eventTopic->valuestring, "HardwareFailure")) ignore = 1;
    if (!ignore && strstr(eventTopic->valuestring, "SystemReady")) ignore = 1;
    if (!ignore && strstr(eventTopic->valuestring, "ClientStatus")) ignore = 1;
    if (!ignore && strstr(eventTopic->valuestring, "RingPowerLimitExceeded")) ignore = 1;
    if (!ignore && strstr(eventTopic->valuestring, "PTZPowerFailure")) ignore = 1;
    if (!ignore && strstr(eventTopic->valuestring, "SystemInitializing")) ignore = 1;
    if (!ignore && strstr(eventTopic->valuestring, "Network")) ignore = 1;
    if (!ignore && strstr(eventTopic->valuestring, "xinternal_data")) ignore = 1;
    if (!ignore && strstr(eventTopic->valuestring, "xinternal_data")) ignore = 1;
    if (ignore) {
        cJSON_Delete(eventTopic);
        return;
    }

    ACAP_Settings_Lock();
    int enabled = event_enabled(eventTopic->valuestring);
    ACAP_Settings_Unlock();
    if (!enabled) {
        cJSON_Delete(eventTopic);
        return;
    }

    char topic[256];
    snprintf(topic, sizeof(topic), "event/%s/%s", ACAP_DEVICE_Prop("serial"), eventTopic->valuestring);
    cJSON_Delete(eventTopic);
    MQTT_Publish_JSON(topic, event, 0, 0);
}

/* ------------------------------------------------------------------
 * Image capture and MQTT publish
 * Uses VDO to create a temporary JPEG stream, grab one frame,
 * base64-encode it and publish to image/{serial}, one image per lens.
 * Lens N is VDO channel N.
 * Resolution: 640x360 for 16:9, otherwise closest width>=640 from
 * VDO channel resolutions.
 * ------------------------------------------------------------------ */
static void Capture_And_Publish_Lens_Image(int lens) {
    const char *aspect  = Lens_Aspect(lens);
    const char *serial  = ACAP_DEVICE_Prop("serial");  /* used in MQTT topic */
    if (!serial) serial = "000000000000";
    if (!aspect)  aspect = "16:9";

    /* Determine target resolution and fetch rotation from the lens's scene settings */
    unsigned int target_w = 640, target_h = 360;
    int rotation = 0;
    {
        cJSON *scene = Lens_Get(lens, "scene");
        cJSON *rot = scene ? cJSON_GetObjectItem(scene, "rotation") : NULL;
        if (rot) rotation = rot->valueint;
        cJSON_Delete(scene);
    }

    {
        GError *chErr = NULL;
        VdoChannel *ch = vdo_channel_get((guint)lens, &chErr);
        if (ch) {
            if (strcmp(aspect, "16:9") != 0) {
                /* Find smallest supported resolution with width >= 640 */
                VdoResolutionSet *rset = vdo_channel_get_resolutions(ch, NULL, &chErr);
                if (rset) {
                    unsigned int best_area = UINT_MAX;
                    for (size_t i = 0; i < rset->count; i++) {
                        unsigned int w = rset->resolutions[i].width;
                        unsigned int h = rset->resolutions[i].height;
                        if (w >= 640) {
                            unsigned int area = w * h;
                            if (area < best_area) {
                                best_area = area;
                                target_w  = w;
                                target_h  = h;
                            }
                        }
                    }
                    g_free(rset);
                }
            }
            if (chErr) g_clear_error(&chErr);
            g_object_unref(ch);
        } else {
            if (chErr) g_clear_error(&chErr);
        }
    }

    LOG_TRACE("Capturing lens %d image %ux%u (aspect %s, rotation %u)\n", lens, target_w, target_h, aspect, rotation);

    /* Create a one-shot JPEG stream */
    GError *error = NULL;
    VdoMap *settings = vdo_map_new();
    if (!settings) { LOG_WARN("Image capture: vdo_map_new failed\n"); return; }

    vdo_map_set_uint32(settings, "channel", (guint32)lens);
    vdo_map_set_uint32(settings, "format",  VDO_FORMAT_JPEG);
    vdo_map_set_uint32(settings, "width",   target_w);
    vdo_map_set_uint32(settings, "height",  target_h);
    vdo_map_set_uint32(settings, "buffer.count", 2);
    vdo_map_set_string(settings, "image.fit", "scale");

    VdoStream *stream = vdo_stream_new(settings, NULL, &error);
    g_object_unref(settings);
    if (!stream) {
        LOG_WARN("Image capture: failed to create VDO stream: %s\n",
                 error ? error->message : "unknown");
        if (error) g_clear_error(&error);
        return;
    }

    if (!vdo_stream_start(stream, &error)) {
        LOG_WARN("Image capture: failed to start stream: %s\n",
                 error ? error->message : "unknown");
        if (error) g_clear_error(&error);
        g_object_unref(stream);
        return;
    }

    VdoBuffer *buffer = vdo_stream_get_buffer(stream, &error);
    if (!buffer) {
        LOG_WARN("Image capture: failed to get buffer: %s\n",
                 error ? error->message : "unknown");
        if (error) g_clear_error(&error);
        vdo_stream_stop(stream);
        g_object_unref(stream);
        return;
    }

    /* Encode JPEG bytes as base64.
     * VdoBuffer is a typedef for VdoFrame, so frame functions work directly. */
    const guchar *data = (const guchar *)vdo_buffer_get_data(buffer);
    gsize         size = vdo_frame_get_size(buffer);
    gchar        *b64  = g_base64_encode(data, size);

    /* Build payload — serial/name/location are added automatically by MQTT_Publish_JSON */
    cJSON *payload = cJSON_CreateObject();
    Lens_Add_To_Payload(payload, lens);
    cJSON_AddNumberToObject(payload, "rotation",  (double)rotation);
    cJSON_AddStringToObject(payload, "aspect",    aspect);
    cJSON_AddNumberToObject(payload, "timestamp", ACAP_DEVICE_Timestamp());
    cJSON_AddStringToObject(payload, "image",     b64 ? b64 : "");

    char topic[80];
    snprintf(topic, sizeof(topic), "image/%s", serial);
    MQTT_Publish_JSON(topic, payload, 0, 0);

    cJSON_Delete(payload);
    if (b64) g_free(b64);
    g_object_unref(buffer);

    vdo_stream_stop(stream);
    g_object_unref(stream);

    LOG("Lens %d image published to %s\n", lens, topic);
}

static void Capture_And_Publish_Image(gboolean only_new_lenses) {
    if (!publishImage) return;
    int count = Lens_Count();
    for (int i = 0; i < MAX(1, count); ++i) {
        int lens = count ? Lens_Number(i) : 1; /* video can work without analytics */
        unsigned bit = 1U << lens;
        if (!only_new_lenses || !(connectionImageLenses & bit)) {
            Capture_And_Publish_Lens_Image(lens);
            connectionImageLenses |= bit;
        }
    }
}

/* GLib idle callback — safe to call vdo_stream_get_buffer here */
static gboolean Image_Idle_Capture(gpointer user_data) {
    (void)user_data;
    Capture_And_Publish_Image(FALSE);
    return G_SOURCE_REMOVE;
}

/* Noon timer: fires once per day at 12:00 local time.
 * Rescheduled after each shot for exactly 24 h.          */
static gboolean Noon_Image_Timer(gpointer user_data);

static void Schedule_Noon_Image(void) {
    /* Cancel any existing timer */
    if (image_noon_timer_id) {
        g_source_remove(image_noon_timer_id);
        image_noon_timer_id = 0;
    }
    /* Seconds from now until next 12:00 */
    int sec_since_midnight = ACAP_DEVICE_Seconds_Since_Midnight();
    int noon = 12 * 3600;
    int delay = noon - sec_since_midnight;
    if (delay <= 0) delay += 24 * 3600;   /* already past noon today */
    image_noon_timer_id = g_timeout_add_seconds((guint)delay, Noon_Image_Timer, NULL);
    LOG_TRACE("%s: Next image scheduled in %d min\n", __func__, delay / 60);
}

static gboolean Noon_Image_Timer(gpointer user_data) {
    (void)user_data;
    image_noon_timer_id = 0;
    if (publishImage)
        g_idle_add(Image_Idle_Capture, NULL);
    Schedule_Noon_Image();          /* reschedule for tomorrow */
    return G_SOURCE_REMOVE;
}

static gboolean MQTT_Publish_Device_Status(gpointer user_data) {
    if (!publishStatus)
        return G_SOURCE_CONTINUE;

    cJSON* payload = cJSON_CreateObject();
    cJSON_AddStringToObject(payload, "model", ACAP_DEVICE_Prop("model"));
    cJSON_AddNumberToObject(payload, "Network_Kbps", (int)ACAP_DEVICE_Network_Average());
    cJSON_AddNumberToObject(payload, "CPU_average", (int)(ACAP_DEVICE_CPU_Average() * 100));
    cJSON_AddNumberToObject(payload, "Uptime_Hours", (int)(ACAP_DEVICE_Uptime() / 3600));

    char topic[256];
    snprintf(topic, sizeof(topic), "status/%s", ACAP_DEVICE_Prop("serial"));
    MQTT_Publish_JSON(topic, payload, 0, 0);
    cJSON_Delete(payload);

    return G_SOURCE_CONTINUE;
}

/* Connection announcements and subscription changes are serialized on the main loop. */
static void Publish_Connected(void) {
    char topic[64];
    cJSON* message;
    snprintf(topic, sizeof(topic), "connect/%s", ACAP_DEVICE_Prop("serial"));
    message = cJSON_CreateObject();
    cJSON_AddTrueToObject(message, "connected");
    cJSON_AddStringToObject(message, "model", ACAP_DEVICE_Prop("model"));
    cJSON_AddStringToObject(message, "address", ACAP_DEVICE_Prop("IPv4"));
    cJSON_AddNumberToObject(message, "lenses", Lens_Count());
    cJSON *labels = ObjectDetection_Labels();
    if (labels)
        cJSON_AddItemToObject(message, "labels", labels);
    MQTT_Publish_JSON(topic, message, 0, 1);
    cJSON_Delete(message);
}

/* Startup can discover more lenses after the broker connects. Capture each
 * lens once for that connection, even if a watchdog recovery re-adds it. */
static gboolean Capture_Connection_Images(gpointer unused) {
    if (g_atomic_int_get(&mqttConnectionState) == MQTT_ANNOUNCED)
        Capture_And_Publish_Image(TRUE);
    return G_SOURCE_REMOVE;
}

static gboolean MQTT_Connected_On_Main(gpointer unused) {
    if (!g_atomic_int_compare_and_exchange(&mqttConnectionState, MQTT_ANNOUNCEMENT_PENDING, MQTT_ANNOUNCED))
        return G_SOURCE_REMOVE;
    connectionImageLenses = 0;
    Publish_Connected();
    MQTT_Publish_Device_Status(NULL);
    if (publishImage) {
        g_idle_add(Capture_Connection_Images, NULL);
        Schedule_Noon_Image();
    }
    return G_SOURCE_REMOVE;
}

static void Detection_Subscriptions_Changed(void) {
    int lenses[LENS_MAX];
    int count = VOD_Lenses(lenses, LENS_MAX);
    unsigned previous = 0, current = 0;
    for (int i = 0; i < Lens_Count(); ++i)
        previous |= 1U << Lens_Number(i);
    for (int i = 0; i < count; ++i)
        current |= 1U << lenses[i];
    Lens_Set_Active(lenses, count);
    ACAP_STATUS_SetBool("objectdetection", "connected", count > 0);
    ACAP_STATUS_SetString("objectdetection", "status", count ? "OK" : "Object detection is not available");
    if (current != previous && g_atomic_int_get(&mqttConnectionState) == MQTT_ANNOUNCED) {
        Publish_Connected();
        if (publishImage && (current & ~connectionImageLenses))
            g_idle_add(Capture_Connection_Images, NULL);
    }
}

void Main_MQTT_Status(int state) {
    char topic[64];
    cJSON* message = 0;

    switch (state) {
        case MQTT_INITIALIZING:
            LOG("%s: Initializing\n", __func__);
            break;
        case MQTT_CONNECTING:
            LOG("%s: Connecting\n", __func__);
            break;
        case MQTT_CONNECTED:
        case MQTT_RECONNECTED:
            if (g_atomic_int_compare_and_exchange(&mqttConnectionState, MQTT_OFFLINE, MQTT_ANNOUNCEMENT_PENDING))
                g_main_context_invoke(NULL, MQTT_Connected_On_Main, NULL);
            break;
        case MQTT_DISCONNECTING:
            g_atomic_int_set(&mqttConnectionState, MQTT_OFFLINE);
            snprintf(topic, sizeof(topic), "connect/%s", ACAP_DEVICE_Prop("serial"));
            message = cJSON_CreateObject();
            cJSON_AddFalseToObject(message, "connected");
            cJSON_AddStringToObject(message, "address", ACAP_DEVICE_Prop("IPv4"));
            MQTT_Publish_JSON(topic, message, 0, 1);
            cJSON_Delete(message);
            break;
        case MQTT_RECONNECTING:
        case MQTT_DISCONNECTED:
            LOG("%s: Disconnect\n", __func__);
            g_atomic_int_set(&mqttConnectionState, MQTT_OFFLINE);
            break;
    }
}

void Main_MQTT_Subscription_Message(const char *topic, const char *payload) {
    LOG_TRACE("Message arrived: %s %s\n", topic, payload);
}

static GMainLoop *main_loop = NULL;

static gboolean signal_handler(gpointer user_data) {
    LOG("Received SIGTERM, initiating shutdown\n");
    if (main_loop && g_main_loop_is_running(main_loop)) {
        g_main_loop_quit(main_loop);
    }
    return G_SOURCE_REMOVE;
}

static void HTTP_ObjectDetections(const ACAP_HTTP_Response response, const ACAP_HTTP_Request request) {
    const char *method = ACAP_HTTP_Get_Method(request);
    if (!method) {
        ACAP_HTTP_Respond_Error(response, 400, "Bad request");
        return;
    }

    if (strcmp(method, "GET") != 0) {
        ACAP_HTTP_Respond_Error(response, 405, "Method Not Allowed - Use GET");
        return;
    }

    /* &lens=N picks the lens for list, trackers and paths (default 1) */
    char *lens_param = ACAP_HTTP_Request_Param(request, "lens");
    int lens = lens_param ? atoi(lens_param) : 1;
    free(lens_param);
    if (!Lens_Valid(lens)) {
        ACAP_HTTP_Respond_Error(response, 400, "Invalid lens");
        return;
    }

    /* GET objectdetections?list=1 -> latest detection list for the UI overlay */
    char *list_param = ACAP_HTTP_Request_Param(request, "list");
    if (list_param) {
        free(list_param);
        gint64 now = g_get_monotonic_time();
        char *json = NULL;
        gint64 taken = 0;
        /* Printed under the lock: the main loop frees the list when it hands
         * over the next one. That waits at most one print, a few times a second. */
        G_LOCK(detections_snapshot);
        detections_snapshot_polled[lens] = now;
        if (detections_snapshot[lens]) {
            json = cJSON_PrintUnformatted(detections_snapshot[lens]);
            taken = detections_snapshot_time[lens];
        }
        G_UNLOCK(detections_snapshot);

        /* age: ms since the list was captured; -1 = nothing captured yet */
        gint64 age = json ? (now - taken) / 1000 : -1;
        char *body = g_strdup_printf("{\"age\":%" G_GINT64_FORMAT ",\"list\":%s}",
                                     age, json ? json : "[]");
        cJSON_free(json);
        ACAP_HTTP_Header_JSON(response);
        ACAP_HTTP_Respond_Data(response, strlen(body), body);
        g_free(body);
        return;
    }

    /* GET objectdetections?trackers=1 -> latest tracker message per object */
    char *trackers_param = ACAP_HTTP_Request_Param(request, "trackers");
    if (trackers_param) {
        free(trackers_param);
        char *body = Trackers_Snapshot_Print(lens);
        if (!body) {
            ACAP_HTTP_Respond_Error(response, 500, "Failed to create response");
            return;
        }
        ACAP_HTTP_Header_JSON(response);
        ACAP_HTTP_Respond_Data(response, strlen(body), body);
        cJSON_free(body);
        return;
    }

    /* GET objectdetections?paths=<seq>&boot=<boot> -> paths published after seq
     * (-1, or a boot from another run of the app: all kept) */
    char *paths_param = ACAP_HTTP_Request_Param(request, "paths");
    if (paths_param) {
        gint64 since = g_ascii_strtoll(paths_param, NULL, 10);
        free(paths_param);
        char *boot_param = ACAP_HTTP_Request_Param(request, "boot");
        gint64 boot = boot_param ? g_ascii_strtoll(boot_param, NULL, 10) : 0;
        free(boot_param);
        char *body = Recent_Paths_Print(lens, since, boot);
        if (!body) {
            ACAP_HTTP_Respond_Error(response, 500, "Failed to create response");
            return;
        }
        ACAP_HTTP_Header_JSON(response);
        ACAP_HTTP_Respond_Data(response, strlen(body), body);
        free(body);
        return;
    }

    cJSON *result = cJSON_CreateObject();
    if (!result) {
        ACAP_HTTP_Respond_Error(response, 500, "Failed to create response");
        return;
    }

    cJSON *object_detection_status = ACAP_STATUS_Group("objectdetection");
    cJSON *detections_status = ACAP_STATUS_Group("detections");
    cJSON *labels = ObjectDetection_Labels();

    if (object_detection_status)
        cJSON_AddItemToObject(result, "objectdetection", cJSON_Duplicate(object_detection_status, 1));
    if (detections_status)
        cJSON_AddItemToObject(result, "detections", cJSON_Duplicate(detections_status, 1));
    if (labels)
        cJSON_AddItemToObject(result, "labels", labels);

    ACAP_HTTP_Respond_JSON(response, result);
    cJSON_Delete(result);
}

void Settings_Updated_Callback(const char* service, cJSON* data) {

    char *json = cJSON_PrintUnformatted(data);
    if( json ) {
        LOG("Settings updated for service '%s': %s\n", service, json);
        free(json);
    } else {
        LOG("Settings updated for service '%s'\n", service);
    }

    if (strcmp(service, "publish") == 0) {
        publishEvents = cJSON_IsTrue(cJSON_GetObjectItem(data, "events"));
        publishDetections = cJSON_IsTrue(cJSON_GetObjectItem(data, "detections"));
        publishTracker = cJSON_IsTrue(cJSON_GetObjectItem(data, "tracker"));
        publishPath = cJSON_IsTrue(cJSON_GetObjectItem(data, "path"));
        publishOccupancy = cJSON_IsTrue(cJSON_GetObjectItem(data, "occupancy"));
        publishStatus = cJSON_IsTrue(cJSON_GetObjectItem(data, "status"));
        publishGeospace = cJSON_IsTrue(cJSON_GetObjectItem(data, "geospace"));
        publishAnomaly = cJSON_IsTrue(cJSON_GetObjectItem(data, "anomaly"));
        int previouslyPublishingImage = publishImage;
        publishImage = cJSON_IsTrue(cJSON_GetObjectItem(data, "image"));
        if (publishImage && !previouslyPublishingImage && g_atomic_int_get(&mqttConnectionState) == MQTT_ANNOUNCED) {
            /* User just enabled image publishing — send one immediately */
            g_idle_add(Image_Idle_Capture, NULL);
            Schedule_Noon_Image();
        } else if (!publishImage && previouslyPublishingImage) {
            /* Disabled — cancel noon timer */
            if (image_noon_timer_id) {
                g_source_remove(image_noon_timer_id);
                image_noon_timer_id = 0;
            }
        }
    }

    /* scene, stitch, markers, matrix (lens 1) and lenses (lens 2..N): Lens.c
     * re-applies each lens whose settings changed */
    Lens_Settings_Updated(service, data);

    if (strcmp(service, "occupancy") == 0)
        Occupancy_Load_Areas();
}

void HandleVersionUpdateConfigurations(cJSON* settings) {
    if (!settings) return;
    cJSON* scene = cJSON_GetObjectItem(settings, "scene");
    if (!scene) {
        scene = cJSON_CreateObject();
        cJSON_AddItemToObject(settings, "scene", scene);
    }
    if (!cJSON_GetObjectItem(scene, "maxIdle"))
        cJSON_AddNumberToObject(scene, "maxIdle", 0);
    if (!cJSON_GetObjectItem(scene, "maxStill"))
        cJSON_AddNumberToObject(scene, "maxStill", 0);
    if (!cJSON_GetObjectItem(scene, "stillThreshold"))
        cJSON_AddNumberToObject(scene, "stillThreshold", 2);
    if (!cJSON_GetObjectItem(scene, "tracker_confidence"))
        cJSON_AddTrueToObject(scene, "tracker_confidence");
    if (!cJSON_GetObjectItem(scene, "hanging_objects"))
        cJSON_AddNumberToObject(scene, "hanging_objects", 5);

    if (!cJSON_GetObjectItem(scene, "minWidth"))
        cJSON_AddNumberToObject(scene, "minWidth", 10);
    if (!cJSON_GetObjectItem(scene, "minHeight"))
        cJSON_AddNumberToObject(scene, "minHeight", 10);
    if (!cJSON_GetObjectItem(scene, "maxWidth"))
        cJSON_AddNumberToObject(scene, "maxWidth", 800);
    if (!cJSON_GetObjectItem(scene, "maxHeight"))
        cJSON_AddNumberToObject(scene, "maxHeight", 10);
    if (!cJSON_GetObjectItem(scene, "aoi")) {
        cJSON* aoi = cJSON_CreateObject();
        cJSON_AddNumberToObject(aoi, "x1", 50);
        cJSON_AddNumberToObject(aoi, "x2", 950);
        cJSON_AddNumberToObject(aoi, "y1", 50);
        cJSON_AddNumberToObject(aoi, "y2", 950);
        cJSON_AddItemToObject(scene, "aoi", aoi);
    }
    if (!cJSON_GetObjectItem(scene, "aoi_polygon"))
        cJSON_AddArrayToObject(scene, "aoi_polygon");
    if (!cJSON_GetObjectItem(scene, "exclusions"))
        cJSON_AddArrayToObject(scene, "exclusions");
    if (!cJSON_GetObjectItem(scene, "ignoreClass"))
        cJSON_AddArrayToObject(scene, "ignoreClass");
    if (!cJSON_GetObjectItem(scene, "cutoff")) {
        cJSON* cutoff = cJSON_CreateObject();
        cJSON_AddFalseToObject(cutoff, "active");
        cJSON_AddNumberToObject(cutoff, "x1", 50);
        cJSON_AddNumberToObject(cutoff, "y1", 50);
        cJSON_AddNumberToObject(cutoff, "x2", 950);
        cJSON_AddNumberToObject(cutoff, "y2", 950);
        cJSON_AddItemToObject(scene, "cutoff", cutoff);
    }

    cJSON* publish = cJSON_GetObjectItem(settings, "publish");
    if (!publish) {
        publish = cJSON_CreateObject();
        cJSON_AddItemToObject(settings, "publish", publish);
    }
    if (!cJSON_GetObjectItem(publish, "geospace"))
        cJSON_AddFalseToObject(publish, "geospace");
    if (!cJSON_GetObjectItem(publish, "image"))
        cJSON_AddFalseToObject(publish, "image");

    if (!cJSON_GetObjectItem(settings, "markers"))
        cJSON_AddArrayToObject(settings, "markers");
    if (!cJSON_GetObjectItem(settings, "matrix"))
        cJSON_AddArrayToObject(settings, "matrix");
    if (!cJSON_IsArray(cJSON_GetObjectItem(settings, "lenses"))) {
        cJSON_DeleteItemFromObject(settings, "lenses");
        cJSON_AddArrayToObject(settings, "lenses");
    }
}

int main(void) {
    openlog(APP_PACKAGE, LOG_PID | LOG_CONS, LOG_USER);
    LOG("------ Starting ACAP Service ------\n");

    /* Own the default main context from the start, before ACAP_Init starts
     * the FastCGI thread. g_main_context_invoke() from any other thread (FastCGI,
     * the VOD subscriber) then always queues onto the main loop, also during
     * startup (see od_queue_callbacks in ObjectDetection.c), while calls from
     * this thread still run at once. g_main_loop_run() nests on this ownership. */
    g_main_context_acquire(NULL);

    ACAP_Settings_Lock();
    cJSON* settings = ACAP_Init(APP_PACKAGE, Settings_Updated_Callback);
    HandleVersionUpdateConfigurations(settings);
    ACAP_Settings_Unlock();

    ACAP_STATUS_SetObject("detections", "paths", cJSON_CreateArray());

    ACAP_EVENTS_SetCallback(Event_Callback);

    cJSON* eventSubscriptions = ACAP_FILE_Read("settings/subscriptions.json");
    cJSON* subscription = eventSubscriptions ? eventSubscriptions->child : 0;
    while (subscription) {
        ACAP_EVENTS_Subscribe(subscription, NULL);
        subscription = subscription->next;
    }

    /* Stitch takes per-lens settings from Lens_Init, which applies every lens's
     * settings before detection starts delivering frames. The capacity is read
     * once: detection must run on exactly the lenses that were configured. */
    Stitch_Init(Publish_Path);
    int lensCapacity = VOD_Lens_Capacity();
    Lens_Init(lensCapacity);

    Lens_Set_Active(NULL, 0);
    ACAP_STATUS_SetBool("objectdetection", "connected", 0);
    ACAP_STATUS_SetString("objectdetection", "status", "Starting object detection");
    if (!ObjectDetection_Init(Detections_Data, Tracker_Data, lensCapacity, Detection_Subscriptions_Changed))
        Detection_Subscriptions_Changed();

    GeoSpace_Init();
    ACAP_Settings_Lock();
    Occupancy_Load_Areas();
    ACAP_Settings_Unlock();
    g_timeout_add_seconds(15 * 60, MQTT_Publish_Device_Status, NULL);

	ACAP_EVENTS_Add_Event("anomaly", "DataQ: Anomaly", 1);
    ACAP_HTTP_Node("objectdetections", HTTP_ObjectDetections);
    main_loop = g_main_loop_new(NULL, FALSE);
    GSource *signal_source = g_unix_signal_source_new(SIGTERM);
    if (signal_source) {
        g_source_set_callback(signal_source, signal_handler, NULL, NULL);
        g_source_attach(signal_source, NULL);
    } else {
        LOG_WARN("Signal detection failed");
    }

    MQTT_Init(Main_MQTT_Status, Main_MQTT_Subscription_Message);
    ACAP_Set_Config("mqtt", MQTT_Settings());

    g_main_loop_run(main_loop);

    LOG("Terminating and cleaning up %s\n", APP_PACKAGE);
    Main_MQTT_Status(MQTT_DISCONNECTING);
    VOD_Shutdown();
    MQTT_Cleanup();
    ACAP_Cleanup();
    g_main_context_release(NULL);
    closelog();
    return 0;
}

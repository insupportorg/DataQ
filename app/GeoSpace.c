/*------------------------------------------------------------------
 *  Fred Juhlin (2025)
 *------------------------------------------------------------------*/

#include <stdio.h>
#include <stdlib.h>
#include <math.h>
#include <syslog.h>
#include "ACAP.h"
#include "cJSON.h"
#include "GeoSpace.h"
#include "Lens.h"
#include "linmatrix/inc/lm_lib.h"

#define LOG(fmt, args...)    { syslog(LOG_INFO, fmt, ## args); printf(fmt, ## args);}
#define LOG_WARN(fmt, args...)    { syslog(LOG_WARNING, fmt, ## args); printf(fmt, ## args);}
//#define LOG_TRACE(fmt, args...)    { syslog(LOG_WARNING, fmt, ## args); printf(fmt, ## args);}
#define LOG_TRACE(fmt, args...)    {}

typedef struct {
    lm_mat_t H;
    lm_mat_elem_t h_data[9];
    bool initialized;
} GeoSpace_Matrix_t;

// One homography per lens, indexed by lens (slot 0 unused). Set from the settings
// thread and read on the main loop, so guarded by geo_mutex.
static GeoSpace_Matrix_t gMatrix[LENS_MAX + 1];
static GMutex geo_mutex;

static int geospace_valid_lens(int lens) {
    return lens >= 1 && lens <= LENS_MAX;
}

// Status geospace.active is lens 1, geospace.active_N lens N
static void geospace_status(int lens, int active) {
    char name[16];
    if (lens == 1)
        snprintf(name, sizeof(name), "active");
    else
        snprintf(name, sizeof(name), "active_%d", lens);
    ACAP_STATUS_SetBool("geospace", name, active);
}

int GeoSpace_Matrix(int lens, cJSON* matrix) {
	LOG_TRACE("%s: Entry\n",__func__);
    if (!geospace_valid_lens(lens))
        return 0;
    int active = 0;
    g_mutex_lock(&geo_mutex);
    GeoSpace_Matrix_t *m = &gMatrix[lens];
    if (!matrix || !cJSON_IsArray(matrix) || cJSON_GetArraySize(matrix) != 9) {
        // Stop transforming with an old matrix
        m->initialized = false;
    } else {
        for (int i = 0; i < 9; i++) {
            cJSON* element = cJSON_GetArrayItem(matrix, i);
            m->h_data[i] = (lm_mat_elem_t)(element ? element->valuedouble : 0.0);
        }
        // lm_mat_set only points H at h_data, so it can be set again
        m->initialized = lm_mat_set(&m->H, 3, 3, m->h_data, 9) == LM_SUCCESS;
        active = m->initialized;
    }
    g_mutex_unlock(&geo_mutex);
    geospace_status(lens, active);
	LOG_TRACE("%s: Exit\n",__func__);
    return active;
}

int GeoSpace_Active(int lens) {
    if (!geospace_valid_lens(lens))
        return 0;
    g_mutex_lock(&geo_mutex);
    int active = gMatrix[lens].initialized;
    g_mutex_unlock(&geo_mutex);
    return active;
}

int
GeoSpace_transform(int lens, int x, int y, double *lat, double *lon) {
    LOG_TRACE("%s: Enter\n",__func__);

   // Initialize output parameters
    if (lat) *lat = 0;
    if (lon) *lon = 0;

    if (!geospace_valid_lens(lens) || !lat || !lon) {
        return 0;
    }

    // Create point vector [x, y, 1]
    lm_mat_t p;
    lm_mat_elem_t p_data[3] = {(lm_mat_elem_t)x, (lm_mat_elem_t)y, 1.0};
    if (lm_mat_set(&p, 3, 1, p_data, 3) != LM_SUCCESS) {
        return 0;
    }

    // Result vector
    lm_mat_t result;
    lm_mat_elem_t result_data[3] = {0};
    if (lm_mat_set(&result, 3, 1, result_data, 3) != LM_SUCCESS) {
        return 0;
    }

    // Compute transformation using the lens's matrix
    g_mutex_lock(&geo_mutex);
    GeoSpace_Matrix_t *m = &gMatrix[lens];
    int ok = m->initialized && lm_oper_gemm(false, false, 1.0, &m->H, &p, 0.0, &result) == LM_SUCCESS;
    g_mutex_unlock(&geo_mutex);
    if (!ok) {
        return 0;
    }

    // Convert to homogeneous coordinates
    lm_mat_elem_t w = result_data[2];
    if (fabs(w) > 1e-10) {
        *lon = (double)(result_data[0] / w);
        *lat = (double)(result_data[1] / w);
    }
    LOG_TRACE("%s: Exit\n",__func__);
	return 1;
}

static void
GeoSpace_HTTP_transform(const ACAP_HTTP_Response response, const ACAP_HTTP_Request request) {
	LOG_TRACE("%s: Enter\n",__func__);

    char* lensParam = ACAP_HTTP_Request_Param(request, "lens");
    int lens = lensParam ? atoi(lensParam) : 1;
    free(lensParam);
    if (!geospace_valid_lens(lens)) {
        ACAP_HTTP_Respond_Error(response, 400, "Invalid lens");
        return;
    }

    if (!GeoSpace_Active(lens)) {
        ACAP_HTTP_Respond_Error(response, 500, "No valid transformation matrix");
        return;
    }

    char* xParam = ACAP_HTTP_Request_Param(request, "x");
    char* yParam = ACAP_HTTP_Request_Param(request, "y");

    if(!xParam || !yParam) {
        free(xParam);
        free(yParam);
        ACAP_HTTP_Respond_Error(response, 400, "Invalid input");
        return;
    }

    double x = atof(xParam);
    double y = atof(yParam);
    free(xParam);
    free(yParam);

    if (x < 0 || x > 1000 || y < 0 || y > 1000) {
        ACAP_HTTP_Respond_Error(response, 400, "Coordinates out of range (0-1000)");
        return;
    }

    double lat, lon;

    GeoSpace_transform(lens, x, y, &lat, &lon);
    
    cJSON *locationData = cJSON_CreateObject();
    cJSON_AddNumberToObject(locationData, "lat", lat);
    cJSON_AddNumberToObject(locationData, "lon", lon);    

    ACAP_HTTP_Respond_JSON(response, locationData);
	cJSON_Delete(locationData);
	LOG_TRACE("%s: Exit %f, %f\n",__func__,lat,lon);
}

void
GeoSpace_Init() {
    LOG_TRACE("%s: Enter\n",__func__);
    // The matrices are set per lens by Lens.c; this only adds the HTTP endpoint
    ACAP_HTTP_Node("geospace", GeoSpace_HTTP_transform);
	
    LOG_TRACE("%s: Exit\n",__func__);
}

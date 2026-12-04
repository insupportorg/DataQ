/*------------------------------------------------------------------
 *  Lens.h - per-lens settings of multilens cameras
 *
 *  Lens numbers are 1-based: lens N is VAPIX camera=N and VDO channel N.
 *  Lens 1 keeps the top-level settings (scene, anomaly, stitch, markers,
 *  matrix). Lens 2..N keep theirs in settings "lenses": [{"lens":N, ...}].
 *  A key a lens has not saved falls back to a default derived from lens 1
 *  (same filters, no geometry).
 *------------------------------------------------------------------*/

#ifndef LENS_H
#define LENS_H

#include "cJSON.h"
#include "VOD.h"

#define LENS_MAX VOD_MAX_LENSES

/* Applies every lens's settings for lenses 1..capacity (before detection starts)
 * and registers the "lens" HTTP endpoint. */
void        Lens_Init(int capacity);

/* The lenses detection runs on (ascending). Publishes device "lenses". */
void        Lens_Set_Active(const int* lenses, int count);

int         Lens_Count(void);              /* Active lenses, at least 1 */
int         Lens_Number(int index);        /* Lens of index 0..Lens_Count()-1 */
int         Lens_Valid(int lens);          /* 1..LENS_MAX */
const char* Lens_Aspect(int lens);         /* Sensor aspect, e.g. "16:9" */

/* Effective "scene", "anomaly", "stitch", "markers" or "matrix" of a lens.
 * Returns an owned snapshot. The caller must cJSON_Delete it. */
cJSON*      Lens_Get(int lens, const char* key);

/* Settings_Updated_Callback hook: re-applies the lenses whose settings changed */
void        Lens_Settings_Updated(const char* service, cJSON* data);

#endif

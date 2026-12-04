/*------------------------------------------------------------------
 *  Fred Juhlin (2025)
 *------------------------------------------------------------------*/
 
#ifndef ObjectDetection_H
#define ObjectDetection_H

#include "cJSON.h"

// detections: the current list of one lens. Tracker payloads carry their "lens".
typedef void (*ObjectDetection_Callback)( cJSON *detections, int lens );
typedef void (*TrackerDetection_Callback)( cJSON *detections, int timer );
//Subscribers are responsible for deleting the cJSON object.

int		ObjectDetection_Init( ObjectDetection_Callback detections, TrackerDetection_Callback tracker);
// Applies a lens's scene and restarts that lens's trackers. aspect: the lens's sensor aspect ("16:9"), NULL for the device's.
void	ObjectDetection_Config( int lens, cJSON* scene, const char* aspect );
void	ObjectDetection_Reset();
cJSON*	ObjectDetection_Labels(void);

#endif
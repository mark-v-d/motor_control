#include "rtapi.h"
#ifdef RTAPI
#include "rtapi_app.h"
#endif
#include "hal.h"
#include "hal_pin.hh"
#include <vector>
#include <cmath>

static int comp_id;

/* Calculate speed from encoder count
*/

#ifdef MODULE_INFO
MODULE_DESCRIPTION("Encoder count to speed")
MODULE_LICENSE("GPL");
#endif // MODULE_INFO

#include <string>
using namespace std::string_literals;

/******************************************************************************/
class speed_t {
    // Inputs
    hal_pin_s32 position;	// from encoder
    hal_pin_s32 index;		// from encoder
    hal_pin_real speed_cmd;	// from motion

    hal_pin_s32 mincount;	// Minimum encoder counts to compute speed
    hal_pin_real maxtime;	// Timeout for low speeds.
    hal_pin_real scale;		// Factor to scale mm to encoder units
    hal_pin_real at_speed_factor; // for at_speed

    hal_pin_u32 cpr;		// counts per revolution
    hal_pin_bool index_enable;	// Spindle synchronisation

    // Outputs
    hal_pin_real speed;		// RPS
    hal_pin_real speed_rpm;
    hal_pin_real revolutions;	// Spindle synchronisation
    hal_pin_bool at_speed;
    hal_pin_s32 index_delta;	// Increments between index pulses
    hal_pin_s32 index_error;	// Last index |delta|!=cpr
    hal_pin_u32 index_fails;	// number of times an index error occurred

    uint64_t dt;
    int32_t old;
    int32_t latched_index;
    int32_t old_index;
    int32_t index_d;
public:
    bool init(int i) {
	std::string prefix="speed."+std::to_string(i)+".";
	auto pin=[&](hal_pdir_t dir,std::string name, auto p) {
	    return p->create(comp_id,dir,(prefix+name).c_str());
	};
	dt=0;
	return
	    pin(HAL_IN, "position", &position) ||
	    pin(HAL_IN, "index", &index) ||
	    pin(HAL_IN, "speed_cmd", &speed_cmd) ||

	    pin(HAL_IN, "mincount", &mincount) ||
	    pin(HAL_IN, "maxtime", &maxtime) ||
	    pin(HAL_IN, "scale", &scale) ||
	    pin(HAL_IN, "at_speed_factor", &at_speed_factor) ||

	    pin(HAL_IN, "cpr", &cpr) ||
	    pin(HAL_IO, "index_enable", &index_enable) ||

	    pin(HAL_OUT, "speed", &speed) ||
	    pin(HAL_OUT, "speed_rpm", &speed_rpm) ||
	    pin(HAL_OUT, "revolutions", &revolutions) ||
	    pin(HAL_OUT, "at-speed", &at_speed) ||
	    pin(HAL_OUT, "index_delta", &index_delta) ||
	    pin(HAL_OUT, "index_error", &index_error) ||
	    pin(HAL_OUT, "index_fails", &index_fails) ||
	    0;
    }

    auto compute(long period) {
	int32_t current=*position;
	dt+=period;
	if(current-old>*mincount || current-old<-*mincount
	    || 1e-9*dt>*maxtime
	) {
	    auto s=*scale*std::abs(current-old)/dt;
	    *speed=s;
	    *speed_rpm=s*60;
	    dt=0;
	    old=current;
	    double f=*at_speed_factor;
	    double cmd=*speed_cmd;
	    *at_speed=cmd<f*s && s<f*cmd;
	}

	if(*index_enable && *index!=index_d) {
	    latched_index=*index;
	    *index_enable=0;
	}
	*revolutions=double(*position-latched_index)/(*cpr);

	if(old_index!=*index) {
	    *index_delta=*index-old_index;
	    old_index=*index;
	    if(*index_delta!=*cpr && -(*index_delta)!=*cpr) {
		*index_error=*index_delta;
		(*index_fails)++;
	    }
	}
	index_d=*index;
    }
};


std::vector<speed_t*> state;

static void compute(void*, long period)
{
    for(auto x: state)
	x->compute(period);
}


////////////////////////////////////////////////////////////////////////////////
static int count=0;
RTAPI_MP_INT(count, "number of controllers");

extern "C" int rtapi_app_main(void)
{
    int r = 0;
    comp_id = hal_init("speed");
    if(comp_id < 0)
	return comp_id;

    for(int i=0; !r && i<count; i++) {
        auto p=reinterpret_cast<speed_t*>(
	    hal_malloc(sizeof(speed_t)));
        r=p->init(i);
	state.push_back(p);
    }

    if(!r)
	r = hal_export_funct("speed.compute", compute, NULL,
	    0, comp_id);
    if(r) {
        hal_exit(comp_id);
    } else {
        hal_ready(comp_id);
    }
    return r;
}

extern "C" void rtapi_app_exit(void)
{
    hal_exit(comp_id);
}

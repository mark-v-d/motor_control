#ifndef HARDWARE_H
#define HARDWARE_H

#include <chrono>
#include <atomic>
#include <stdint.h>
#include "gpio.h"
#include "ccu8.h"
#include "hrpwm0.h"

constexpr float trigger_HZ=4500.0;

extern std::atomic<uint32_t> sleep_counter;

template <class T>
inline void sleep(T time)
{
    using tick_t=std::chrono::duration<uint32_t,std::ratio<1,int(trigger_HZ)>>;
    auto ticks=std::chrono::duration_cast<tick_t>(time);
    sleep_counter;
    while(sleep_counter<ticks.count())
	;
}

void set_timestamp();
uint32_t get_timestamp();

#include "gpio.h"

static gpio::output<0,7> LED0;
static gpio::output<0,11> LED1;
static gpio::output<0,4> LED2;
static gpio::output<0,2> LED3;

static gpio::pin<2,1> CLK_RMII;
static gpio::pin<0,1> CRS_DV;
static gpio::pin<2,2> RXD0;
static gpio::pin<2,3> RXD1;
static gpio::pin<2,4> RXER;
static gpio::pin<2,7> MDC;
static gpio::pin<2,0> MDIO;
static gpio::pin<2,8> TXD0;
static gpio::pin<2,9> TXD1;
static gpio::pin<2,5> TX_EN;
static gpio::output<1,0> ETH_RESET;
static gpio::output<0,9> SUPPLY_VOLTAGE;


static gpio::output<0,10> HB_EN;
static hrpwm0::out<0,5> HB0_HR;
static gpio::output<0,3> HB1_HR;
static gpio::output<0,6> HB2_HR;

static gpio::output<0,8> ENC_5V;
static gpio::output<1,9> ENC_12V;
static gpio::output<1,15> ENC_DIR;
static gpio::pin<1,5> ENC_TXD;
static gpio::pin<1,4> ENC_RXD;

static gpio::pin<14,7> ENC_SIN;
static gpio::pin<14,14> ENC_SIN_A;
static gpio::pin<14,6> ENC_COS;

static gpio::pin<0,0> ENC_RXD2;
static gpio::pin<1,3> ENC_A;
static gpio::pin<1,2> ENC_B;
static gpio::pin<1,1> ENC_Z;

static gpio::pin<14,0> CUR0;
static gpio::pin<14,8> CUR1;
static gpio::pin<14,4> CUR2;

/*
    CUR2	connected to load output of VFD.

*/

using namespace std::chrono_literals;

constexpr ccu8::resolution_t pwm_time=1.0s/18000;

/*
    Allocated units:
    CCU80 -> PWM
    CCU40 -> POSIF0
    CCU41 -> POSIF1
*/

#endif

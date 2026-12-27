// C++ wrapper around the opaque pin references of the 64-bit HAL API.
//
// LinuxCNC removed the hal_float_t/hal_bit_t/hal_s32_t/hal_u32_t types: a
// pin is now an opaque handle that must be read with hal_get_xxx() and
// written with hal_set_xxx(). These wrappers keep the old "pointer" syntax,
// so '*pin' can still be read, assigned, incremented etc.
//
// The 32-bit pin types use the si32/ui32 accessors, which keep the
// 32-bit wrap-around behaviour the encoder arithmetic relies on.
#pragma once

#include "hal.h"

namespace hal_pin_detail {

struct real_tr {
    using handle=hal_real_t;
    using value_type=rtapi_real;
    static value_type get(handle h) { return hal_get_real(h); }
    static void set(handle h, value_type v) { hal_set_real(h,v); }
    static int create(int c, hal_pdir_t d, handle *h, const char *n) {
	return hal_pin_new_real(c,d,h,0.0,"%s",n);
    }
};

struct bool_tr {
    using handle=hal_bool_t;
    using value_type=rtapi_bool;
    static value_type get(handle h) { return hal_get_bool(h); }
    static void set(handle h, value_type v) { hal_set_bool(h,v); }
    static int create(int c, hal_pdir_t d, handle *h, const char *n) {
	return hal_pin_new_bool(c,d,h,false,"%s",n);
    }
};

struct s32_tr {
    using handle=hal_sint_t;
    using value_type=rtapi_s32;
    static value_type get(handle h) { return hal_get_si32(h); }
    static void set(handle h, value_type v) { hal_set_si32(h,v); }
    static int create(int c, hal_pdir_t d, handle *h, const char *n) {
	return hal_pin_new_si32(c,d,h,0,"%s",n);
    }
};

struct u32_tr {
    using handle=hal_uint_t;
    using value_type=rtapi_u32;
    static value_type get(handle h) { return hal_get_ui32(h); }
    static void set(handle h, value_type v) { hal_set_ui32(h,v); }
    static int create(int c, hal_pdir_t d, handle *h, const char *n) {
	return hal_pin_new_ui32(c,d,h,0,"%s",n);
    }
};

template<class Tr> class pin {
    typename Tr::handle h;
public:
    using value_type=typename Tr::value_type;

    // Proxy returned by operator*: behaves like the pin's value.
    class ref {
	typename Tr::handle h;
    public:
	explicit ref(typename Tr::handle h) : h(h) {}
	operator value_type() const { return Tr::get(h); }
	ref &operator=(value_type v) { Tr::set(h,v); return *this; }
	ref &operator=(ref const &o) { Tr::set(h,o); return *this; }
	ref &operator+=(value_type v) { Tr::set(h,Tr::get(h)+v); return *this; }
	ref &operator-=(value_type v) { Tr::set(h,Tr::get(h)-v); return *this; }
	ref &operator++() { return *this+=1; }
	ref &operator--() { return *this-=1; }
	value_type operator++(int) { value_type v=*this; ++*this; return v; }
	value_type operator--(int) { value_type v=*this; --*this; return v; }
    };

    ref operator*() const { return ref(h); }

    int create(int comp_id, hal_pdir_t dir, const char *name) {
	return Tr::create(comp_id,dir,&h,name);
    }
};

} // namespace hal_pin_detail

using hal_pin_real=hal_pin_detail::pin<hal_pin_detail::real_tr>;
using hal_pin_bool=hal_pin_detail::pin<hal_pin_detail::bool_tr>;
using hal_pin_s32=hal_pin_detail::pin<hal_pin_detail::s32_tr>;
using hal_pin_u32=hal_pin_detail::pin<hal_pin_detail::u32_tr>;

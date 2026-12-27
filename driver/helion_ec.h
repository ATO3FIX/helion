/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * HELION EC / WMI Hardware Control Driver Header (Universal Edition)
 * Target: Acer Predator & Nitro Gaming v4 Laptops (Intel & AMD), including
 *         Predator Helios Neo 16 AI (PHN16-73, board Macan_ARX, BIOS V1.28)
 *
 * Implements the Acer WMID Gaming v4 (7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56)
 * and Acer BatteryControl (79772EC5-04B1-4BFD-843C-61E7F77B6CC9) interfaces.
 */

#ifndef _HELION_EC_H_
#define _HELION_EC_H_

#include <linux/bits.h>
#include <linux/bitfield.h>
#include <linux/device.h>
#include <linux/mutex.h>
#include <linux/types.h>
#include <linux/version.h>

#define HELION_DRIVER_NAME	"helion-ec"
#define HELION_MODULE_NAME	"helion_ec"
#define HELION_DRIVER_VERSION	"1.1.0-universal"

/*
 * Acer WMI GUIDs verified present on Predator PHN16-73 (Macan_ARX, BIOS V1.28):
 *   7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56 -> ACPI WMI object BH (Gaming v4)
 *   79772EC5-04B1-4BFD-843C-61E7F77B6CC9 -> ACPI WMI object BE (BatteryControl)
 */
#define HELION_WMI_GAMING_GUID		"7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56"
#define HELION_WMI_BATTERY_GUID		"79772EC5-04B1-4BFD-843C-61E7F77B6CC9"

/*
 * Acer WMID Gaming v4 ACPI Method IDs (GUID 7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56)
 */
#define WMID_SET_GAMING_LED_METHODID		2
#define WMID_GET_GAMING_SYS_INFO_METHODID	5
#define WMID_SET_GAMING_STATIC_LED_METHODID	6
#define WMID_SET_GAMING_FAN_BEHAVIOR_METHODID	14
#define WMID_GET_GAMING_FAN_BEHAVIOR_METHODID	15
#define WMID_SET_GAMING_FAN_SPEED_METHODID	16
#define WMID_GET_GAMING_FAN_SPEED_METHODID	17
#define WMID_SET_GAMING_RGB_KB_METHODID		20
#define WMID_GET_GAMING_RGB_KB_METHODID		21
#define WMID_SET_GAMING_MISC_SETTING_METHODID	22
#define WMID_GET_GAMING_MISC_SETTING_METHODID	23

/*
 * Acer WMI BatteryControl Method IDs (GUID 79772EC5-04B1-4BFD-843C-61E7F77B6CC9)
 */
#define WMID_GET_BATT_INFO_METHODID		19
#define WMID_GET_BATT_HEALTH_STATUS_METHODID	20
#define WMID_SET_BATT_HEALTH_CONTROL_METHODID	21
#define WMID_GET_BATT_FUNC_DATA_METHODID	22
#define WMID_SET_BATT_FUNC_DATA_METHODID	23

/* Battery Health Control function bitmasks */
#define ACER_BATT_NUMBER_PRIMARY		0x01
#define ACER_BATT_FUNC_QUERY_ALL		0x01
#define ACER_BATT_HEALTH_CAP_BIT		BIT(1)
#define ACER_BATT_CALIB_CAP_BIT			BIT(2)
#define ACER_BATT_HEALTH_MASK			0x01
#define ACER_BATT_CALIB_MASK			0x02

/*
 * Gaming Sys Info (Method ID 5) query commands:
 * Format: (sensor_id << 8) | query_op, where query_op 0x01 = read value.
 */
#define ACER_WMID_CMD_GET_SUPPORTED_SENSORS	0x0000
#define ACER_WMID_CMD_GET_CPU_TEMP		0x0101
#define ACER_WMID_CMD_GET_CPU_FAN_SPEED		0x0201
#define ACER_WMID_CMD_GET_SYS_TEMP		0x0501
#define ACER_WMID_CMD_GET_GPU_FAN_SPEED		0x0601
#define ACER_WMID_CMD_GET_GPU_TEMP		0x0A01

/* Sanity bounds for EC telemetry readings */
#define HELION_EC_TEMP_MIN_C			1
#define HELION_EC_TEMP_MAX_C			130
#define HELION_EC_FAN_MAX_RPM			15000

/*
 * Fan Behavior (Method ID 14) bit-packing:
 *   bits 15:0  -> fan selection bitmap (CPU = BIT(0), GPU = BIT(3))
 *   bits 17:16 -> CPU fan mode (1=auto, 2=turbo, 3=manual)
 *   bits 23:22 -> GPU fan mode (1=auto, 2=turbo, 3=manual)
 */
#define ACER_FAN_CPU_BITMAP			BIT_ULL(0)
#define ACER_FAN_GPU_BITMAP			BIT_ULL(3)
#define ACER_FAN_ALL_BITMAP			(ACER_FAN_CPU_BITMAP | ACER_FAN_GPU_BITMAP)

#define ACER_FAN_CPU_MODE_MASK			GENMASK_ULL(17, 16)
#define ACER_FAN_GPU_MODE_MASK			GENMASK_ULL(23, 22)

enum helion_wmi_fan_mode {
	ACER_FAN_MODE_AUTO	= 1,
	ACER_FAN_MODE_TURBO	= 2,
	ACER_FAN_MODE_MANUAL	= 3,
};

/*
 * Fan Speed (Method ID 16) bit-packing:
 *   bits 7:0  -> fan index (0x01 = CPU, 0x04 = GPU)
 *   bits 15:8 -> speed percentage (0..100)
 */
#define ACER_FAN_SPEED_IDX_MASK			GENMASK_ULL(7, 0)
#define ACER_FAN_SPEED_PCT_MASK			GENMASK_ULL(15, 8)
#define ACER_FAN_IDX_CPU			0x01
#define ACER_FAN_IDX_GPU			0x04

/*
 * Gaming Misc Settings (Method ID 22 set / Method ID 23 get):
 *   Set input u64: bits 7:0  = setting index, bits 15:8 = value byte
 *   Get input u64: bits 7:0  = setting index
 *   Get output u64: byte 0   = status (0=ok), byte 1 = value
 *                   (bytes 2:1 = 16-bit mask for SUPPORTED_PROFILES)
 */
#define ACER_MISC_SETTING_IDX_MASK		GENMASK_ULL(7, 0)
#define ACER_MISC_SETTING_VAL_MASK		GENMASK_ULL(15, 8)
#define ACER_MISC_STATUS_MASK			GENMASK_ULL(7, 0)
#define ACER_MISC_OUT_VAL_MASK			GENMASK_ULL(15, 8)
#define ACER_MISC_OUT_MASK16			GENMASK_ULL(23, 8)

enum helion_misc_setting {
	ACER_WMID_MISC_KB_TIMEOUT		= 0x0001,
	ACER_WMID_MISC_USB_CHARGING		= 0x0003,
	ACER_WMID_MISC_BOOT_ANIMATION		= 0x0005,
	ACER_WMID_MISC_LCD_OVERRIDE		= 0x0008,
	ACER_WMID_MISC_SUPPORTED_PROFILES	= 0x000A,
	ACER_WMID_MISC_PLATFORM_PROFILE		= 0x000B,
};

/*
 * Predator v4 Thermal Profile firmware values (Misc Setting 0x000B)
 */
enum helion_predator_v4_profile {
	ACER_PREDATOR_V4_PROFILE_QUIET		= 0x00,
	ACER_PREDATOR_V4_PROFILE_BALANCED	= 0x01,
	ACER_PREDATOR_V4_PROFILE_PERFORMANCE	= 0x04,
	ACER_PREDATOR_V4_PROFILE_TURBO		= 0x05,
	ACER_PREDATOR_V4_PROFILE_ECO		= 0x06,
};

/* High-level HELION thermal profile enum (matches CONTRACT.md) */
enum helion_thermal_profile {
	HELION_PROFILE_QUIET = 0,
	HELION_PROFILE_BALANCED,
	HELION_PROFILE_PERFORMANCE,
	HELION_PROFILE_TURBO,
	HELION_PROFILE_CUSTOM,
	HELION_PROFILE_ECO,
};

/* Four-zone RGB effect modes (matches CONTRACT.md) */
enum helion_rgb_mode {
	HELION_RGB_STATIC	= 0,
	HELION_RGB_BREATHING	= 1,
	HELION_RGB_NEON		= 2,
	HELION_RGB_WAVE		= 3,
	HELION_RGB_SHIFTING	= 4,
	HELION_RGB_ZOOM		= 5,
	HELION_RGB_MAX		= 5,
};

#define HELION_RGB_PAYLOAD_SIZE			16
#define HELION_RGB_STATIC_PAYLOAD_SIZE		4
#define HELION_RGB_ZONES			4

struct helion_rgb_state {
	u8 mode;
	u8 speed;
	u8 brightness;
	u8 direction;
	u8 r;
	u8 g;
	u8 b;
	u8 zone_rgb[HELION_RGB_ZONES][3];
};

struct helion_ec_data {
	struct device *dev;
	struct device *hwmon_dev;
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)
	struct device *pprof_dev;
#endif
	struct mutex wmi_lock;

	bool has_gaming_wmi;
	bool has_battery_wmi;
	bool has_pprof;

	/* Cached control state */
	enum helion_thermal_profile thermal_profile;
	u16 supported_profiles_mask;

	enum helion_wmi_fan_mode cpu_fan_mode;
	enum helion_wmi_fan_mode gpu_fan_mode;
	u8 cpu_fan_pwm_pct;
	u8 gpu_fan_pwm_pct;

	bool battery_limiter;
	bool battery_calibration;
	bool usb_charging;
	bool lcd_override;
	bool boot_sound;

	struct helion_rgb_state rgb;

	/* Guarded raw WMI query last result */
	u32 raw_last_method;
	u64 raw_last_arg;
	u64 raw_last_result;
	bool raw_has_result;
};

#endif /* _HELION_EC_H_ */

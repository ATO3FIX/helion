// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * HELION EC / WMI Kernel Driver for Acer Predator Helios Neo 16 AI (PHN16-73)
 *
 * Target Hardware:
 *   Product: Acer Predator PHN16-73 (Predator Helios Neo 16 AI)
 *   Board:   Macan_ARX (BIOS V1.28)
 *   WMI:     Gaming v4 (7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56)
 *            BatteryControl (79772EC5-04B1-4BFD-843C-61E7F77B6CC9)
 *
 * Exposes:
 *   - Platform sysfs interface at /sys/devices/platform/helion-ec/
 *   - Linux hwmon device "helion_ec" (fans, PWM, EC temperatures)
 *   - Linux platform_profile integration (6.12..6.19 and 7.2+ compatible)
 *
 * Coexistence with upstream acer-wmi:
 *   This driver registers its own platform device ("helion-ec") and invokes
 *   WMI methods via the ACPI WMI subsystem without claiming WMI bus devices
 *   exclusively or colliding with /sys/devices/platform/acer-wmi/. On PHN16-73
 *   systems where stock acer-wmi lacks Predator v4 quirks, both modules can
 *   safely coexist; optionally acer-wmi can be blacklisted via modprobe.d.
 */

#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/acpi.h>
#include <linux/capability.h>
#include <linux/dmi.h>
#include <linux/err.h>
#include <linux/hwmon.h>
#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/minmax.h>
#include <linux/module.h>
#include <linux/platform_device.h>
#include <linux/platform_profile.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/sysfs.h>
#include <linux/version.h>

#include "helion_ec.h"

/* Module parameters */
static bool force_phn16_73;
module_param(force_phn16_73, bool, 0444);
MODULE_PARM_DESC(force_phn16_73,
		 "Force loading on non-matching DMI systems (default: 0)");

static bool auto_probe_generic = true;
module_param(auto_probe_generic, bool, 0444);
MODULE_PARM_DESC(auto_probe_generic,
		 "Auto-probe unlisted Acer laptops exposing Gaming v4 WMI GUID (default: 1)");

static bool enable_raw_wmi;
module_param(enable_raw_wmi, bool, 0600);
MODULE_PARM_DESC(enable_raw_wmi,
		 "Enable root-only wmi_raw_query sysfs interface (default: 0, unsafe)");

static bool register_platform_profile = true;
module_param(register_platform_profile, bool, 0444);
MODULE_PARM_DESC(register_platform_profile,
		 "Register with Linux platform_profile subsystem (default: 1)");

static struct platform_device *helion_pdev;

#define HELION_DMI_PRODUCT(_ident, _prod) {				\
	.ident = _ident,						\
	.matches = {							\
		DMI_MATCH(DMI_SYS_VENDOR, "Acer"),			\
		DMI_MATCH(DMI_PRODUCT_NAME, _prod),			\
	},								\
}

/*
 * DMI match table covering Acer Predator & Nitro Gaming v4 families
 * (Intel & AMD platforms). Substring matching covers SKU suffixes
 * (e.g. "PHN16-71" matches "Predator PHN16-71" and "PHN16-71-...").
 */
static const struct dmi_system_id helion_dmi_table[] = {
	/* Predator Helios Neo family */
	{
		.ident = "Acer Predator PHN16-73 (Macan_ARX)",
		.matches = {
			DMI_MATCH(DMI_SYS_VENDOR, "Acer"),
			DMI_MATCH(DMI_PRODUCT_NAME, "Predator PHN16-73"),
			DMI_MATCH(DMI_BOARD_NAME, "Macan_ARX"),
		},
	},
	{
		.ident = "Acer Macan_ARX Platform",
		.matches = {
			DMI_MATCH(DMI_SYS_VENDOR, "Acer"),
			DMI_MATCH(DMI_BOARD_NAME, "Macan_ARX"),
		},
	},
	HELION_DMI_PRODUCT("Acer Predator PHN16-73", "PHN16-73"),
	HELION_DMI_PRODUCT("Acer Predator PHN16-72", "PHN16-72"),
	HELION_DMI_PRODUCT("Acer Predator PHN16-71", "PHN16-71"),
	HELION_DMI_PRODUCT("Acer Predator PHN16S-71", "PHN16S-71"),
	HELION_DMI_PRODUCT("Acer Predator PHN18-71", "PHN18-71"),

	/* Predator Helios family */
	HELION_DMI_PRODUCT("Acer Predator PH16-71", "PH16-71"),
	HELION_DMI_PRODUCT("Acer Predator PH16-72", "PH16-72"),
	HELION_DMI_PRODUCT("Acer Predator PH18-71", "PH18-71"),
	HELION_DMI_PRODUCT("Acer Predator PH18-72", "PH18-72"),
	HELION_DMI_PRODUCT("Acer Predator PH315-55", "PH315-55"),
	HELION_DMI_PRODUCT("Acer Predator PH317-56", "PH317-56"),

	/* Predator Triton family */
	HELION_DMI_PRODUCT("Acer Predator PT14-51", "PT14-51"),
	HELION_DMI_PRODUCT("Acer Predator PT16-51", "PT16-51"),
	HELION_DMI_PRODUCT("Acer Predator PTX17-71", "PTX17-71"),

	/* Nitro Gaming v4 family (Intel & AMD) */
	HELION_DMI_PRODUCT("Acer Nitro AN16-41", "AN16-41"),
	HELION_DMI_PRODUCT("Acer Nitro AN16-42", "AN16-42"),
	HELION_DMI_PRODUCT("Acer Nitro AN16-51", "AN16-51"),
	HELION_DMI_PRODUCT("Acer Nitro AN16S-61", "AN16S-61"),
	HELION_DMI_PRODUCT("Acer Nitro ANV15-51", "ANV15-51"),
	HELION_DMI_PRODUCT("Acer Nitro ANV16-41", "ANV16-41"),
	HELION_DMI_PRODUCT("Acer Nitro AN515-58", "AN515-58"),
	{ }
};
MODULE_DEVICE_TABLE(dmi, helion_dmi_table);

/* =========================================================================
 * Low-Level Acer WMI Transport Helpers (Caller must hold data->wmi_lock)
 * ========================================================================= */

static int helion_wmi_exec_buf(const char *guid, u32 method_id,
			       const void *in_buf, size_t in_len,
			       void *out_buf, size_t out_len)
{
	struct acpi_buffer input = {
		.length = in_len,
		.pointer = (void *)in_buf,
	};
	struct acpi_buffer output = { ACPI_ALLOCATE_BUFFER, NULL };
	union acpi_object *obj;
	acpi_status status;
	int ret = 0;

	status = wmi_evaluate_method(guid, 0, method_id, &input,
				     out_buf ? &output : NULL);
	if (ACPI_FAILURE(status))
		return -EIO;

	if (!out_buf)
		return 0;

	obj = output.pointer;
	if (!obj)
		return -ENODATA;

	memset(out_buf, 0, out_len);

	switch (obj->type) {
	case ACPI_TYPE_BUFFER:
		if (obj->buffer.length == 0 || !obj->buffer.pointer) {
			ret = -ENODATA;
		} else {
			size_t copy_len = min_t(size_t, out_len,
						obj->buffer.length);
			memcpy(out_buf, obj->buffer.pointer, copy_len);
		}
		break;
	case ACPI_TYPE_INTEGER: {
		__le64 val = cpu_to_le64(obj->integer.value);
		size_t copy_len = min_t(size_t, out_len, sizeof(val));

		memcpy(out_buf, &val, copy_len);
		break;
	}
	default:
		ret = -EPROTO;
		break;
	}

	kfree(obj);
	return ret;
}

static int helion_gaming_wmi_u64(struct helion_ec_data *data, u32 method_id,
				 u64 in_val, u64 *out_val)
{
	__le64 in_le = cpu_to_le64(in_val);
	__le64 out_le = 0;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	if (!data->has_gaming_wmi)
		return -ENODEV;

	ret = helion_wmi_exec_buf(HELION_WMI_GAMING_GUID, method_id,
				  &in_le, sizeof(in_le),
				  out_val ? &out_le : NULL,
				  out_val ? sizeof(out_le) : 0);
	if (ret)
		return ret;

	if (out_val)
		*out_val = le64_to_cpu(out_le);

	return 0;
}

static int helion_gaming_get_sys_info(struct helion_ec_data *data,
				      u32 cmd, u64 *result)
{
	__le32 in_le = cpu_to_le32(cmd);
	__le64 out_le = 0;
	u64 val;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	if (!data->has_gaming_wmi)
		return -ENODEV;

	ret = helion_wmi_exec_buf(HELION_WMI_GAMING_GUID,
				  WMID_GET_GAMING_SYS_INFO_METHODID,
				  &in_le, sizeof(in_le),
				  &out_le, sizeof(out_le));
	if (ret)
		return ret;

	val = le64_to_cpu(out_le);
	/* Byte 0 is firmware status code (0 == success) */
	if ((val & 0xFF) != 0)
		return -EIO;

	*result = val;
	return 0;
}

static int helion_gaming_get_misc(struct helion_ec_data *data,
				  enum helion_misc_setting setting,
				  u16 *out_val)
{
	u64 res = 0;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	ret = helion_gaming_wmi_u64(data, WMID_GET_GAMING_MISC_SETTING_METHODID,
				    FIELD_PREP(ACER_MISC_SETTING_IDX_MASK, setting),
				    &res);
	if (ret)
		return ret;

	if (FIELD_GET(ACER_MISC_STATUS_MASK, res) != 0)
		return -EIO;

	if (setting == ACER_WMID_MISC_SUPPORTED_PROFILES)
		*out_val = (u16)FIELD_GET(ACER_MISC_OUT_MASK16, res);
	else
		*out_val = (u16)FIELD_GET(ACER_MISC_OUT_VAL_MASK, res);

	return 0;
}

static int helion_gaming_set_misc(struct helion_ec_data *data,
				  enum helion_misc_setting setting,
				  u8 value)
{
	u64 payload;
	u64 res = 0;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	payload = FIELD_PREP(ACER_MISC_SETTING_IDX_MASK, setting) |
		  FIELD_PREP(ACER_MISC_SETTING_VAL_MASK, value);

	ret = helion_gaming_wmi_u64(data, WMID_SET_GAMING_MISC_SETTING_METHODID,
				    payload, &res);
	if (ret)
		return ret;

	if (FIELD_GET(ACER_MISC_STATUS_MASK, res) != 0)
		return -EIO;

	return 0;
}

/* =========================================================================
 * Fan & Thermal Profile Hardware Operations (Caller must hold data->wmi_lock)
 * ========================================================================= */

static int helion_hw_set_fan_behavior(struct helion_ec_data *data,
				      bool set_cpu, enum helion_wmi_fan_mode cpu_mode,
				      bool set_gpu, enum helion_wmi_fan_mode gpu_mode)
{
	u64 payload = 0;
	u64 res = 0;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	if (set_cpu) {
		payload |= ACER_FAN_CPU_BITMAP;
		payload |= FIELD_PREP(ACER_FAN_CPU_MODE_MASK, cpu_mode);
	}
	if (set_gpu) {
		payload |= ACER_FAN_GPU_BITMAP;
		payload |= FIELD_PREP(ACER_FAN_GPU_MODE_MASK, gpu_mode);
	}

	if (!payload)
		return -EINVAL;

	ret = helion_gaming_wmi_u64(data, WMID_SET_GAMING_FAN_BEHAVIOR_METHODID,
				    payload, &res);
	if (ret)
		return ret;

	if (set_cpu)
		data->cpu_fan_mode = cpu_mode;
	if (set_gpu)
		data->gpu_fan_mode = gpu_mode;

	return 0;
}

static int helion_hw_set_fan_speed(struct helion_ec_data *data,
				   u8 fan_idx, u8 pct)
{
	u64 payload;
	u64 res = 0;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	if (pct > 100)
		return -EINVAL;

	if (fan_idx != ACER_FAN_IDX_CPU && fan_idx != ACER_FAN_IDX_GPU)
		return -EINVAL;

	/* Ensure the targeted fan is in manual mode before writing PWM % */
	if (fan_idx == ACER_FAN_IDX_CPU && data->cpu_fan_mode != ACER_FAN_MODE_MANUAL) {
		ret = helion_hw_set_fan_behavior(data, true, ACER_FAN_MODE_MANUAL,
						 false, data->gpu_fan_mode);
		if (ret)
			return ret;
	} else if (fan_idx == ACER_FAN_IDX_GPU && data->gpu_fan_mode != ACER_FAN_MODE_MANUAL) {
		ret = helion_hw_set_fan_behavior(data, false, data->cpu_fan_mode,
						 true, ACER_FAN_MODE_MANUAL);
		if (ret)
			return ret;
	}

	payload = FIELD_PREP(ACER_FAN_SPEED_IDX_MASK, fan_idx) |
		  FIELD_PREP(ACER_FAN_SPEED_PCT_MASK, pct);

	ret = helion_gaming_wmi_u64(data, WMID_SET_GAMING_FAN_SPEED_METHODID,
				    payload, &res);
	if (ret)
		return ret;

	if (fan_idx == ACER_FAN_IDX_CPU)
		data->cpu_fan_pwm_pct = pct;
	else
		data->gpu_fan_pwm_pct = pct;

	return 0;
}

static int helion_hw_set_thermal_profile(struct helion_ec_data *data,
					 enum helion_thermal_profile profile)
{
	u8 fw_profile;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	switch (profile) {
	case HELION_PROFILE_QUIET:
		fw_profile = ACER_PREDATOR_V4_PROFILE_QUIET;
		break;
	case HELION_PROFILE_BALANCED:
		fw_profile = ACER_PREDATOR_V4_PROFILE_BALANCED;
		break;
	case HELION_PROFILE_PERFORMANCE:
		fw_profile = ACER_PREDATOR_V4_PROFILE_PERFORMANCE;
		break;
	case HELION_PROFILE_TURBO:
		fw_profile = ACER_PREDATOR_V4_PROFILE_TURBO;
		break;
	case HELION_PROFILE_ECO:
		fw_profile = ACER_PREDATOR_V4_PROFILE_ECO;
		break;
	case HELION_PROFILE_CUSTOM:
		/*
		 * Custom profile runs on Balanced thermal envelope while
		 * switching fans to manual control for daemon fan curves.
		 */
		fw_profile = ACER_PREDATOR_V4_PROFILE_BALANCED;
		break;
	default:
		return -EINVAL;
	}

	ret = helion_gaming_set_misc(data, ACER_WMID_MISC_PLATFORM_PROFILE,
				     fw_profile);
	if (ret && profile == HELION_PROFILE_ECO) {
		/* ECO (0x06) may be rejected on AC power; fall back to Quiet */
		fw_profile = ACER_PREDATOR_V4_PROFILE_QUIET;
		ret = helion_gaming_set_misc(data, ACER_WMID_MISC_PLATFORM_PROFILE,
					     fw_profile);
		if (!ret)
			profile = HELION_PROFILE_QUIET;
	}
	if (ret)
		return ret;

	if (profile == HELION_PROFILE_TURBO) {
		if (data->cpu_fan_mode != ACER_FAN_MODE_TURBO ||
		    data->gpu_fan_mode != ACER_FAN_MODE_TURBO)
			helion_hw_set_fan_behavior(data, true, ACER_FAN_MODE_TURBO,
						   true, ACER_FAN_MODE_TURBO);
	} else if (profile == HELION_PROFILE_CUSTOM) {
		if (data->cpu_fan_mode != ACER_FAN_MODE_MANUAL ||
		    data->gpu_fan_mode != ACER_FAN_MODE_MANUAL)
			helion_hw_set_fan_behavior(data, true, ACER_FAN_MODE_MANUAL,
						   true, ACER_FAN_MODE_MANUAL);
	} else {
		if (data->cpu_fan_mode != ACER_FAN_MODE_AUTO ||
		    data->gpu_fan_mode != ACER_FAN_MODE_AUTO)
			helion_hw_set_fan_behavior(data, true, ACER_FAN_MODE_AUTO,
						   true, ACER_FAN_MODE_AUTO);
	}

	data->thermal_profile = profile;
	return 0;
}

static int helion_hw_get_thermal_profile(struct helion_ec_data *data,
					 enum helion_thermal_profile *out)
{
	u16 raw = 0;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	ret = helion_gaming_get_misc(data, ACER_WMID_MISC_PLATFORM_PROFILE, &raw);
	if (ret) {
		*out = data->thermal_profile;
		return ret;
	}

	switch (raw & 0xFF) {
	case ACER_PREDATOR_V4_PROFILE_QUIET:
		data->thermal_profile = HELION_PROFILE_QUIET;
		break;
	case ACER_PREDATOR_V4_PROFILE_BALANCED:
		if (data->thermal_profile != HELION_PROFILE_CUSTOM)
			data->thermal_profile = HELION_PROFILE_BALANCED;
		break;
	case ACER_PREDATOR_V4_PROFILE_PERFORMANCE:
		data->thermal_profile = HELION_PROFILE_PERFORMANCE;
		break;
	case ACER_PREDATOR_V4_PROFILE_TURBO:
		data->thermal_profile = HELION_PROFILE_TURBO;
		break;
	case ACER_PREDATOR_V4_PROFILE_ECO:
		data->thermal_profile = HELION_PROFILE_ECO;
		break;
	default:
		break;
	}

	*out = data->thermal_profile;
	return 0;
}

/* =========================================================================
 * Battery Health Control WMI Helpers (GUID 79772EC5-04B1-4BFD-843C-61E7F77B6CC9)
 * ========================================================================= */

static int helion_hw_get_battery_health(struct helion_ec_data *data,
					bool *limiter, bool *calibration)
{
	u8 in[4] = { ACER_BATT_NUMBER_PRIMARY, ACER_BATT_FUNC_QUERY_ALL, 0, 0 };
	u8 out[8] = { 0 };
	u16 fw_ret;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	if (!data->has_battery_wmi)
		return -ENODEV;

	ret = helion_wmi_exec_buf(HELION_WMI_BATTERY_GUID,
				  WMID_GET_BATT_HEALTH_STATUS_METHODID,
				  in, sizeof(in), out, sizeof(out));
	if (ret)
		return ret;

	/* out[0] = uFunctionList, out[1..2] = uReturn, out[3..7] = uFunctionStatus */
	fw_ret = out[1] | ((u16)out[2] << 8);
	if (fw_ret != 0)
		return -EIO;

	data->battery_limiter = !!(out[3] & BIT(0));
	data->battery_calibration = !!(out[3] & BIT(1));

	if (limiter)
		*limiter = data->battery_limiter;
	if (calibration)
		*calibration = data->battery_calibration;

	return 0;
}

static int helion_hw_set_battery_health(struct helion_ec_data *data,
					u8 func_mask, bool enable)
{
	u8 in[8] = {
		ACER_BATT_NUMBER_PRIMARY,
		func_mask,
		enable ? 0x01 : 0x00,
		0, 0, 0, 0, 0
	};
	u8 out[4] = { 0 };
	u16 fw_ret;
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	if (!data->has_battery_wmi)
		return -ENODEV;

	if (func_mask != ACER_BATT_HEALTH_MASK && func_mask != ACER_BATT_CALIB_MASK)
		return -EINVAL;

	ret = helion_wmi_exec_buf(HELION_WMI_BATTERY_GUID,
				  WMID_SET_BATT_HEALTH_CONTROL_METHODID,
				  in, sizeof(in), out, sizeof(out));
	if (ret)
		return ret;

	fw_ret = out[0] | ((u16)out[1] << 8);
	if (fw_ret != 0)
		return -EIO;

	if (func_mask == ACER_BATT_HEALTH_MASK)
		data->battery_limiter = enable;
	else if (func_mask == ACER_BATT_CALIB_MASK)
		data->battery_calibration = enable;

	return 0;
}

/* =========================================================================
 * Gaming v4 RGB Keyboard WMI Helpers (Method IDs 2, 6, 20, 21)
 * ========================================================================= */

static int helion_hw_set_gaming_led(struct helion_ec_data *data, u32 payload_u32)
{
	__le32 in_le = cpu_to_le32(payload_u32);

	lockdep_assert_held(&data->wmi_lock);

	if (!data->has_gaming_wmi)
		return -ENODEV;

	return helion_wmi_exec_buf(HELION_WMI_GAMING_GUID,
				   WMID_SET_GAMING_LED_METHODID,
				   &in_le, sizeof(in_le), NULL, 0);
}

static int helion_hw_set_four_zone_rgb(struct helion_ec_data *data,
				       u8 mode, u8 speed, u8 brightness,
				       u8 direction, u8 r, u8 g, u8 b)
{
	u8 payload[HELION_RGB_PAYLOAD_SIZE] = { 0 };
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	if (!data->has_gaming_wmi)
		return -ENODEV;

	if (mode > HELION_RGB_MAX || speed > 9 || brightness > 100)
		return -EINVAL;

	/* Normalize direction: firmware uses 1=right-to-left, 2=left-to-right */
	if (direction == 0)
		direction = 1;
	else if (direction > 2)
		return -EINVAL;

	payload[0] = mode;
	payload[1] = speed;
	payload[2] = brightness;
	payload[3] = (mode == HELION_RGB_WAVE) ? 8 : 0;
	payload[4] = direction;
	payload[5] = r;
	payload[6] = g;
	payload[7] = b;
	payload[8] = 0x00;
	payload[9] = 0x01; /* Commit/apply flag */

	ret = helion_wmi_exec_buf(HELION_WMI_GAMING_GUID,
				  WMID_SET_GAMING_RGB_KB_METHODID,
				  payload, sizeof(payload), NULL, 0);
	if (ret)
		return ret;

	/* Wake keyboard backlight LED controller if brightness > 0 */
	if (brightness > 0)
		helion_hw_set_gaming_led(data, 0x01);

	data->rgb.mode = mode;
	data->rgb.speed = speed;
	data->rgb.brightness = brightness;
	data->rgb.direction = direction;
	data->rgb.r = r;
	data->rgb.g = g;
	data->rgb.b = b;

	return 0;
}

static int helion_hw_get_four_zone_rgb(struct helion_ec_data *data)
{
	u8 in[4] = { 0 };
	u8 out[HELION_RGB_PAYLOAD_SIZE] = { 0 };
	int ret;

	lockdep_assert_held(&data->wmi_lock);

	if (!data->has_gaming_wmi)
		return -ENODEV;

	ret = helion_wmi_exec_buf(HELION_WMI_GAMING_GUID,
				  WMID_GET_GAMING_RGB_KB_METHODID,
				  in, sizeof(in), out, sizeof(out));
	if (ret)
		return ret;

	if (out[0] <= HELION_RGB_MAX && out[2] <= 100) {
		data->rgb.mode = out[0];
		data->rgb.speed = min_t(u8, out[1], 9);
		data->rgb.brightness = out[2];
		data->rgb.direction = (out[4] == 2) ? 2 : 1;
		data->rgb.r = out[5];
		data->rgb.g = out[6];
		data->rgb.b = out[7];
	}

	return 0;
}

static int helion_hw_set_per_zone_rgb(struct helion_ec_data *data,
				      const u8 zones[HELION_RGB_ZONES][3],
				      u8 brightness)
{
	u8 static_buf[HELION_RGB_STATIC_PAYLOAD_SIZE];
	int z, ret;

	lockdep_assert_held(&data->wmi_lock);

	if (!data->has_gaming_wmi)
		return -ENODEV;

	if (brightness > 100)
		return -EINVAL;

	for (z = 0; z < HELION_RGB_ZONES; z++) {
		static_buf[0] = BIT(z);
		static_buf[1] = zones[z][0];
		static_buf[2] = zones[z][1];
		static_buf[3] = zones[z][2];

		ret = helion_wmi_exec_buf(HELION_WMI_GAMING_GUID,
					  WMID_SET_GAMING_STATIC_LED_METHODID,
					  static_buf, sizeof(static_buf),
					  NULL, 0);
		if (ret)
			return ret;
	}

	/* Commit static mode + global brightness */
	ret = helion_hw_set_four_zone_rgb(data, HELION_RGB_STATIC, 0,
					  brightness, 1,
					  zones[0][0], zones[0][1], zones[0][2]);
	if (ret)
		return ret;

	memcpy(data->rgb.zone_rgb, zones, sizeof(data->rgb.zone_rgb));
	return 0;
}

/* =========================================================================
 * Platform Profile Subsystem Integration (Linux 6.12..6.19 & 7.2+ compatible)
 * ========================================================================= */

static void helion_notify_pprof(struct helion_ec_data *data)
{
	if (!data->has_pprof)
		return;

#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)
	if (data->pprof_dev)
		platform_profile_notify(data->pprof_dev);
#else
	platform_profile_notify();
#endif
}

static enum platform_profile_option
helion_to_pprof(enum helion_thermal_profile profile)
{
	switch (profile) {
	case HELION_PROFILE_ECO:
		return PLATFORM_PROFILE_LOW_POWER;
	case HELION_PROFILE_QUIET:
		return PLATFORM_PROFILE_QUIET;
	case HELION_PROFILE_BALANCED:
		return PLATFORM_PROFILE_BALANCED;
	case HELION_PROFILE_PERFORMANCE:
		return PLATFORM_PROFILE_BALANCED_PERFORMANCE;
	case HELION_PROFILE_TURBO:
		return PLATFORM_PROFILE_PERFORMANCE;
	case HELION_PROFILE_CUSTOM:
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)
		return PLATFORM_PROFILE_CUSTOM;
#else
		return PLATFORM_PROFILE_BALANCED;
#endif
	default:
		return PLATFORM_PROFILE_BALANCED;
	}
}

static int helion_from_pprof(enum platform_profile_option pprof,
			     enum helion_thermal_profile *out)
{
	switch (pprof) {
	case PLATFORM_PROFILE_LOW_POWER:
		*out = HELION_PROFILE_ECO;
		return 0;
	case PLATFORM_PROFILE_QUIET:
		*out = HELION_PROFILE_QUIET;
		return 0;
	case PLATFORM_PROFILE_BALANCED:
		*out = HELION_PROFILE_BALANCED;
		return 0;
	case PLATFORM_PROFILE_BALANCED_PERFORMANCE:
		*out = HELION_PROFILE_PERFORMANCE;
		return 0;
	case PLATFORM_PROFILE_PERFORMANCE:
		*out = HELION_PROFILE_TURBO;
		return 0;
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)
	case PLATFORM_PROFILE_CUSTOM:
		*out = HELION_PROFILE_CUSTOM;
		return 0;
#endif
	default:
		return -EOPNOTSUPP;
	}
}

#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)

static int helion_pprof_probe(void *drvdata, unsigned long *choices)
{
	set_bit(PLATFORM_PROFILE_LOW_POWER, choices);
	set_bit(PLATFORM_PROFILE_QUIET, choices);
	set_bit(PLATFORM_PROFILE_BALANCED, choices);
	set_bit(PLATFORM_PROFILE_BALANCED_PERFORMANCE, choices);
	set_bit(PLATFORM_PROFILE_PERFORMANCE, choices);
	set_bit(PLATFORM_PROFILE_CUSTOM, choices);
	return 0;
}

static int helion_pprof_get(struct device *dev,
			    enum platform_profile_option *profile)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	enum helion_thermal_profile cur;

	mutex_lock(&data->wmi_lock);
	helion_hw_get_thermal_profile(data, &cur);
	mutex_unlock(&data->wmi_lock);

	*profile = helion_to_pprof(cur);
	return 0;
}

static int helion_pprof_set(struct device *dev,
			    enum platform_profile_option profile)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	enum helion_thermal_profile target;
	int ret;

	ret = helion_from_pprof(profile, &target);
	if (ret)
		return ret;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_thermal_profile(data, target);
	mutex_unlock(&data->wmi_lock);

	return ret;
}

static const struct platform_profile_ops helion_pprof_ops = {
	.probe = helion_pprof_probe,
	.profile_get = helion_pprof_get,
	.profile_set = helion_pprof_set,
};

#else /* Linux < 6.14 legacy platform_profile_handler API */

static struct helion_ec_data *legacy_pprof_data;

static int helion_legacy_pprof_get(struct platform_profile_handler *pprof,
				   enum platform_profile_option *profile)
{
	struct helion_ec_data *data = legacy_pprof_data;
	enum helion_thermal_profile cur;

	if (!data)
		return -ENODEV;

	mutex_lock(&data->wmi_lock);
	helion_hw_get_thermal_profile(data, &cur);
	mutex_unlock(&data->wmi_lock);

	*profile = helion_to_pprof(cur);
	return 0;
}

static int helion_legacy_pprof_set(struct platform_profile_handler *pprof,
				   enum platform_profile_option profile)
{
	struct helion_ec_data *data = legacy_pprof_data;
	enum helion_thermal_profile target;
	int ret;

	if (!data)
		return -ENODEV;

	ret = helion_from_pprof(profile, &target);
	if (ret)
		return ret;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_thermal_profile(data, target);
	mutex_unlock(&data->wmi_lock);

	return ret;
}

static struct platform_profile_handler helion_legacy_pprof_handler = {
	.profile_get = helion_legacy_pprof_get,
	.profile_set = helion_legacy_pprof_set,
};

#endif /* LINUX_VERSION_CODE >= 6.14.0 */

/* =========================================================================
 * Linux hwmon Subsystem ("helion_ec")
 * ========================================================================= */

static const char *const helion_fan_labels[] = {
	"CPU Fan",
	"GPU Fan",
};

static const char *const helion_temp_labels[] = {
	"CPU EC",
	"GPU EC",
	"System EC",
};

static umode_t helion_hwmon_is_visible(const void *drvdata,
				       enum hwmon_sensor_types type,
				       u32 attr, int channel)
{
	switch (type) {
	case hwmon_fan:
		if (channel < 2 &&
		    (attr == hwmon_fan_input || attr == hwmon_fan_label))
			return 0444;
		break;
	case hwmon_pwm:
		if (channel < 2 &&
		    (attr == hwmon_pwm_input || attr == hwmon_pwm_enable))
			return 0644;
		break;
	case hwmon_temp:
		if (channel < 3 &&
		    (attr == hwmon_temp_input || attr == hwmon_temp_label))
			return 0444;
		break;
	default:
		break;
	}

	return 0;
}

static int helion_hwmon_read_string(struct device *dev,
				    enum hwmon_sensor_types type,
				    u32 attr, int channel, const char **str)
{
	if (type == hwmon_fan && attr == hwmon_fan_label && channel < 2) {
		*str = helion_fan_labels[channel];
		return 0;
	}
	if (type == hwmon_temp && attr == hwmon_temp_label && channel < 3) {
		*str = helion_temp_labels[channel];
		return 0;
	}

	return -EOPNOTSUPP;
}

static long helion_fan_mode_to_pwm_enable(enum helion_wmi_fan_mode mode)
{
	switch (mode) {
	case ACER_FAN_MODE_TURBO:
		return 0; /* Full speed / Turbo */
	case ACER_FAN_MODE_MANUAL:
		return 1; /* Manual PWM */
	case ACER_FAN_MODE_AUTO:
	default:
		return 2; /* Automatic EC curve */
	}
}

static int helion_hwmon_read(struct device *dev,
			     enum hwmon_sensor_types type,
			     u32 attr, int channel, long *val)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u64 res = 0;
	u32 cmd;
	int ret;

	switch (type) {
	case hwmon_fan:
		if (attr != hwmon_fan_input || channel >= 2)
			return -EOPNOTSUPP;
		cmd = (channel == 0) ? ACER_WMID_CMD_GET_CPU_FAN_SPEED
				     : ACER_WMID_CMD_GET_GPU_FAN_SPEED;
		mutex_lock(&data->wmi_lock);
		ret = helion_gaming_get_sys_info(data, cmd, &res);
		mutex_unlock(&data->wmi_lock);
		if (ret)
			return ret;
		*val = (long)((res >> 8) & 0xFFFF);
		if (*val > HELION_EC_FAN_MAX_RPM)
			return -ERANGE;
		return 0;

	case hwmon_pwm:
		if (channel >= 2)
			return -EOPNOTSUPP;
		mutex_lock(&data->wmi_lock);
		if (attr == hwmon_pwm_input) {
			u8 pct = (channel == 0) ? data->cpu_fan_pwm_pct
						: data->gpu_fan_pwm_pct;
			*val = DIV_ROUND_CLOSEST((long)pct * 255, 100);
		} else if (attr == hwmon_pwm_enable) {
			enum helion_wmi_fan_mode m =
				(channel == 0) ? data->cpu_fan_mode
					       : data->gpu_fan_mode;
			*val = helion_fan_mode_to_pwm_enable(m);
		} else {
			mutex_unlock(&data->wmi_lock);
			return -EOPNOTSUPP;
		}
		mutex_unlock(&data->wmi_lock);
		return 0;

	case hwmon_temp:
		if (attr != hwmon_temp_input || channel >= 3)
			return -EOPNOTSUPP;
		if (channel == 0)
			cmd = ACER_WMID_CMD_GET_CPU_TEMP;
		else if (channel == 1)
			cmd = ACER_WMID_CMD_GET_GPU_TEMP;
		else
			cmd = ACER_WMID_CMD_GET_SYS_TEMP;

		mutex_lock(&data->wmi_lock);
		ret = helion_gaming_get_sys_info(data, cmd, &res);
		mutex_unlock(&data->wmi_lock);
		if (ret)
			return ret;

		{
			long temp_c = (long)((res >> 8) & 0xFF);

			if (temp_c < HELION_EC_TEMP_MIN_C ||
			    temp_c > HELION_EC_TEMP_MAX_C)
				return -ENODATA;
			*val = temp_c * 1000;
		}
		return 0;

	default:
		return -EOPNOTSUPP;
	}
}

static int helion_hwmon_write(struct device *dev,
			      enum hwmon_sensor_types type,
			      u32 attr, int channel, long val)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	int ret;

	if (type != hwmon_pwm || channel >= 2)
		return -EOPNOTSUPP;

	if (attr == hwmon_pwm_input) {
		u8 pct;
		u8 fan_idx;

		if (val < 0 || val > 255)
			return -EINVAL;
		pct = (u8)DIV_ROUND_CLOSEST(val * 100, 255);
		fan_idx = (channel == 0) ? ACER_FAN_IDX_CPU : ACER_FAN_IDX_GPU;

		mutex_lock(&data->wmi_lock);
		ret = helion_hw_set_fan_speed(data, fan_idx, pct);
		mutex_unlock(&data->wmi_lock);
		return ret;
	}

	if (attr == hwmon_pwm_enable) {
		enum helion_wmi_fan_mode mode;

		switch (val) {
		case 0:
			mode = ACER_FAN_MODE_TURBO;
			break;
		case 1:
			mode = ACER_FAN_MODE_MANUAL;
			break;
		case 2:
			mode = ACER_FAN_MODE_AUTO;
			break;
		default:
			return -EINVAL;
		}

		mutex_lock(&data->wmi_lock);
		if (channel == 0)
			ret = helion_hw_set_fan_behavior(data, true, mode,
							 false, data->gpu_fan_mode);
		else
			ret = helion_hw_set_fan_behavior(data, false, data->cpu_fan_mode,
							 true, mode);
		mutex_unlock(&data->wmi_lock);
		return ret;
	}

	return -EOPNOTSUPP;
}

static const struct hwmon_channel_info *const helion_hwmon_info[] = {
	HWMON_CHANNEL_INFO(fan,
			   HWMON_F_INPUT | HWMON_F_LABEL,
			   HWMON_F_INPUT | HWMON_F_LABEL),
	HWMON_CHANNEL_INFO(pwm,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE),
	HWMON_CHANNEL_INFO(temp,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL),
	NULL
};

static const struct hwmon_ops helion_hwmon_ops = {
	.is_visible = helion_hwmon_is_visible,
	.read = helion_hwmon_read,
	.read_string = helion_hwmon_read_string,
	.write = helion_hwmon_write,
};

static const struct hwmon_chip_info helion_hwmon_chip_info = {
	.ops = &helion_hwmon_ops,
	.info = helion_hwmon_info,
};

/* =========================================================================
 * Platform Sysfs Contract (/sys/devices/platform/helion-ec/)
 * ========================================================================= */

static const char *helion_profile_to_str(enum helion_thermal_profile profile)
{
	switch (profile) {
	case HELION_PROFILE_QUIET:
	case HELION_PROFILE_ECO:
		return "quiet";
	case HELION_PROFILE_BALANCED:
		return "balanced";
	case HELION_PROFILE_PERFORMANCE:
		return "performance";
	case HELION_PROFILE_TURBO:
		return "turbo";
	case HELION_PROFILE_CUSTOM:
		return "custom";
	default:
		return "balanced";
	}
}

static ssize_t thermal_profile_show(struct device *dev,
				    struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	enum helion_thermal_profile cur;

	mutex_lock(&data->wmi_lock);
	helion_hw_get_thermal_profile(data, &cur);
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%s\n", helion_profile_to_str(cur));
}

static ssize_t thermal_profile_store(struct device *dev,
				     struct device_attribute *attr,
				     const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	enum helion_thermal_profile target;
	int ret;

	if (sysfs_streq(buf, "quiet"))
		target = HELION_PROFILE_QUIET;
	else if (sysfs_streq(buf, "balanced"))
		target = HELION_PROFILE_BALANCED;
	else if (sysfs_streq(buf, "performance"))
		target = HELION_PROFILE_PERFORMANCE;
	else if (sysfs_streq(buf, "turbo"))
		target = HELION_PROFILE_TURBO;
	else if (sysfs_streq(buf, "custom"))
		target = HELION_PROFILE_CUSTOM;
	else
		return -EINVAL;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_thermal_profile(data, target);
	mutex_unlock(&data->wmi_lock);
	if (ret)
		return ret;

	helion_notify_pprof(data);
	return count;
}
static DEVICE_ATTR_RW(thermal_profile);

static ssize_t thermal_profile_choices_show(struct device *dev,
					    struct device_attribute *attr,
					    char *buf)
{
	return sysfs_emit(buf, "quiet balanced performance turbo custom\n");
}
static DEVICE_ATTR_RO(thermal_profile_choices);

static ssize_t fan_mode_show(struct device *dev,
			     struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	const char *mode_str;

	mutex_lock(&data->wmi_lock);
	if (data->cpu_fan_mode == ACER_FAN_MODE_TURBO &&
	    data->gpu_fan_mode == ACER_FAN_MODE_TURBO)
		mode_str = "turbo";
	else if (data->cpu_fan_mode == ACER_FAN_MODE_MANUAL ||
		 data->gpu_fan_mode == ACER_FAN_MODE_MANUAL)
		mode_str = "manual";
	else
		mode_str = "auto";
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%s\n", mode_str);
}

static ssize_t fan_mode_store(struct device *dev,
			      struct device_attribute *attr,
			      const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	enum helion_wmi_fan_mode mode;
	int ret;

	if (sysfs_streq(buf, "auto"))
		mode = ACER_FAN_MODE_AUTO;
	else if (sysfs_streq(buf, "turbo"))
		mode = ACER_FAN_MODE_TURBO;
	else if (sysfs_streq(buf, "manual"))
		mode = ACER_FAN_MODE_MANUAL;
	else
		return -EINVAL;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_fan_behavior(data, true, mode, true, mode);
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(fan_mode);

static ssize_t cpu_fan_pwm_show(struct device *dev,
				struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u8 pct;

	mutex_lock(&data->wmi_lock);
	pct = data->cpu_fan_pwm_pct;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u\n", pct);
}

static ssize_t cpu_fan_pwm_store(struct device *dev,
				 struct device_attribute *attr,
				 const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u8 pct;
	int ret;

	ret = kstrtou8(buf, 10, &pct);
	if (ret || pct > 100)
		return -EINVAL;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_fan_speed(data, ACER_FAN_IDX_CPU, pct);
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(cpu_fan_pwm);

static ssize_t gpu_fan_pwm_show(struct device *dev,
				struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u8 pct;

	mutex_lock(&data->wmi_lock);
	pct = data->gpu_fan_pwm_pct;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u\n", pct);
}

static ssize_t gpu_fan_pwm_store(struct device *dev,
				 struct device_attribute *attr,
				 const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u8 pct;
	int ret;

	ret = kstrtou8(buf, 10, &pct);
	if (ret || pct > 100)
		return -EINVAL;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_fan_speed(data, ACER_FAN_IDX_GPU, pct);
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(gpu_fan_pwm);

static ssize_t battery_limiter_show(struct device *dev,
				    struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	bool enabled = false;

	mutex_lock(&data->wmi_lock);
	if (helion_hw_get_battery_health(data, &enabled, NULL))
		enabled = data->battery_limiter;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u\n", enabled ? 1 : 0);
}

static ssize_t battery_limiter_store(struct device *dev,
				     struct device_attribute *attr,
				     const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	bool enable;
	int ret;

	ret = kstrtobool(buf, &enable);
	if (ret)
		return ret;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_battery_health(data, ACER_BATT_HEALTH_MASK, enable);
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(battery_limiter);

static ssize_t battery_calibration_show(struct device *dev,
					struct device_attribute *attr,
					char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	bool enabled = false;

	mutex_lock(&data->wmi_lock);
	if (helion_hw_get_battery_health(data, NULL, &enabled))
		enabled = data->battery_calibration;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u\n", enabled ? 1 : 0);
}

static ssize_t battery_calibration_store(struct device *dev,
					 struct device_attribute *attr,
					 const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	bool enable;
	int ret;

	ret = kstrtobool(buf, &enable);
	if (ret)
		return ret;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_battery_health(data, ACER_BATT_CALIB_MASK, enable);
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(battery_calibration);

static ssize_t usb_charging_show(struct device *dev,
				 struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u16 val = 0;
	bool enabled;

	mutex_lock(&data->wmi_lock);
	if (!helion_gaming_get_misc(data, ACER_WMID_MISC_USB_CHARGING, &val))
		data->usb_charging = !!(val & 0xFF);
	enabled = data->usb_charging;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u\n", enabled ? 1 : 0);
}

static ssize_t usb_charging_store(struct device *dev,
				  struct device_attribute *attr,
				  const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	bool enable;
	int ret;

	ret = kstrtobool(buf, &enable);
	if (ret)
		return ret;

	mutex_lock(&data->wmi_lock);
	ret = helion_gaming_set_misc(data, ACER_WMID_MISC_USB_CHARGING,
				     enable ? 1 : 0);
	if (!ret)
		data->usb_charging = enable;
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(usb_charging);

static ssize_t lcd_override_show(struct device *dev,
				 struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u16 val = 0;
	bool enabled;

	mutex_lock(&data->wmi_lock);
	if (!helion_gaming_get_misc(data, ACER_WMID_MISC_LCD_OVERRIDE, &val))
		data->lcd_override = !!(val & 0xFF);
	enabled = data->lcd_override;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u\n", enabled ? 1 : 0);
}

static ssize_t lcd_override_store(struct device *dev,
				  struct device_attribute *attr,
				  const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	bool enable;
	int ret;

	ret = kstrtobool(buf, &enable);
	if (ret)
		return ret;

	mutex_lock(&data->wmi_lock);
	ret = helion_gaming_set_misc(data, ACER_WMID_MISC_LCD_OVERRIDE,
				     enable ? 1 : 0);
	if (!ret)
		data->lcd_override = enable;
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(lcd_override);

static ssize_t boot_sound_show(struct device *dev,
			       struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u16 val = 0;
	bool enabled;

	mutex_lock(&data->wmi_lock);
	if (!helion_gaming_get_misc(data, ACER_WMID_MISC_BOOT_ANIMATION, &val))
		data->boot_sound = !!(val & 0xFF);
	enabled = data->boot_sound;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u\n", enabled ? 1 : 0);
}

static ssize_t boot_sound_store(struct device *dev,
				struct device_attribute *attr,
				const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	bool enable;
	int ret;

	ret = kstrtobool(buf, &enable);
	if (ret)
		return ret;

	mutex_lock(&data->wmi_lock);
	ret = helion_gaming_set_misc(data, ACER_WMID_MISC_BOOT_ANIMATION,
				     enable ? 1 : 0);
	if (!ret)
		data->boot_sound = enable;
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(boot_sound);

static ssize_t four_zone_rgb_show(struct device *dev,
				  struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	struct helion_rgb_state rgb;

	mutex_lock(&data->wmi_lock);
	helion_hw_get_four_zone_rgb(data);
	rgb = data->rgb;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u,%u,%u,%u,%u,%u,%u\n",
			  rgb.mode, rgb.speed, rgb.brightness,
			  rgb.direction, rgb.r, rgb.g, rgb.b);
}

static ssize_t four_zone_rgb_store(struct device *dev,
				   struct device_attribute *attr,
				   const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	unsigned int mode, speed, brightness, direction, r, g, b;
	int ret;

	if (sscanf(buf, "%u,%u,%u,%u,%u,%u,%u",
		   &mode, &speed, &brightness, &direction, &r, &g, &b) != 7)
		return -EINVAL;

	if (mode > HELION_RGB_MAX || speed > 9 || brightness > 100 ||
	    direction > 2 || r > 255 || g > 255 || b > 255)
		return -EINVAL;

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_four_zone_rgb(data, (u8)mode, (u8)speed,
					  (u8)brightness, (u8)direction,
					  (u8)r, (u8)g, (u8)b);
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(four_zone_rgb);

static ssize_t per_zone_rgb_show(struct device *dev,
				 struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	struct helion_rgb_state rgb;

	mutex_lock(&data->wmi_lock);
	rgb = data->rgb;
	mutex_unlock(&data->wmi_lock);

	return sysfs_emit(buf, "%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u\n",
			  rgb.zone_rgb[0][0], rgb.zone_rgb[0][1], rgb.zone_rgb[0][2],
			  rgb.zone_rgb[1][0], rgb.zone_rgb[1][1], rgb.zone_rgb[1][2],
			  rgb.zone_rgb[2][0], rgb.zone_rgb[2][1], rgb.zone_rgb[2][2],
			  rgb.zone_rgb[3][0], rgb.zone_rgb[3][1], rgb.zone_rgb[3][2],
			  rgb.brightness);
}

static ssize_t per_zone_rgb_store(struct device *dev,
				  struct device_attribute *attr,
				  const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	unsigned int vals[13];
	u8 zones[HELION_RGB_ZONES][3];
	int i, ret;

	if (sscanf(buf, "%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u",
		   &vals[0], &vals[1], &vals[2],
		   &vals[3], &vals[4], &vals[5],
		   &vals[6], &vals[7], &vals[8],
		   &vals[9], &vals[10], &vals[11],
		   &vals[12]) != 13)
		return -EINVAL;

	for (i = 0; i < 12; i++) {
		if (vals[i] > 255)
			return -EINVAL;
	}
	if (vals[12] > 100)
		return -EINVAL;

	for (i = 0; i < HELION_RGB_ZONES; i++) {
		zones[i][0] = (u8)vals[i * 3 + 0];
		zones[i][1] = (u8)vals[i * 3 + 1];
		zones[i][2] = (u8)vals[i * 3 + 2];
	}

	mutex_lock(&data->wmi_lock);
	ret = helion_hw_set_per_zone_rgb(data, zones, (u8)vals[12]);
	mutex_unlock(&data->wmi_lock);

	return ret ? ret : count;
}
static DEVICE_ATTR_RW(per_zone_rgb);

/*
 * Guarded Raw WMI Query Interface (root-only 0600, requires CAP_SYS_ADMIN
 * AND module parameter enable_raw_wmi=1).
 * Write format: "<method_id_hex> <arg_hex>" (e.g. "0x05 0x0201")
 * Read format:  "0x<16-hex-digits>\n"
 */
static ssize_t wmi_raw_query_show(struct device *dev,
				  struct device_attribute *attr, char *buf)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	u64 result;
	bool has_res;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;

	if (!enable_raw_wmi)
		return -EACCES;

	mutex_lock(&data->wmi_lock);
	has_res = data->raw_has_result;
	result = data->raw_last_result;
	mutex_unlock(&data->wmi_lock);

	if (!has_res)
		return sysfs_emit(buf, "0x0000000000000000\n");

	return sysfs_emit(buf, "0x%016llx\n", result);
}

static ssize_t wmi_raw_query_store(struct device *dev,
				   struct device_attribute *attr,
				   const char *buf, size_t count)
{
	struct helion_ec_data *data = dev_get_drvdata(dev);
	char kbuf[64];
	char *p, *tok1, *tok2;
	u32 method_id;
	u64 arg_val;
	u64 res = 0;
	int ret;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;

	if (!enable_raw_wmi)
		return -EACCES;

	if (count == 0 || count >= sizeof(kbuf))
		return -EINVAL;

	memcpy(kbuf, buf, count);
	kbuf[count] = '\0';
	p = strim(kbuf);

	tok1 = strsep(&p, " \t");
	if (!tok1 || !p)
		return -EINVAL;
	tok2 = skip_spaces(p);
	if (!*tok2)
		return -EINVAL;

	ret = kstrtou32(tok1, 0, &method_id);
	if (ret || method_id == 0 || method_id > 0xFF)
		return -EINVAL;

	ret = kstrtou64(tok2, 0, &arg_val);
	if (ret)
		return -EINVAL;

	mutex_lock(&data->wmi_lock);
	ret = helion_gaming_wmi_u64(data, method_id, arg_val, &res);
	if (!ret) {
		data->raw_last_method = method_id;
		data->raw_last_arg = arg_val;
		data->raw_last_result = res;
		data->raw_has_result = true;
	}
	mutex_unlock(&data->wmi_lock);

	if (ret)
		return ret;

	dev_info(dev, "wmi_raw_query method=0x%02x arg=0x%llx -> 0x%016llx\n",
		 method_id, arg_val, res);
	return count;
}
static DEVICE_ATTR(wmi_raw_query, 0600, wmi_raw_query_show, wmi_raw_query_store);

static ssize_t driver_version_show(struct device *dev,
				   struct device_attribute *attr, char *buf)
{
	return sysfs_emit(buf, "%s\n", HELION_DRIVER_VERSION);
}
static DEVICE_ATTR_RO(driver_version);

static struct attribute *helion_ec_attrs[] = {
	&dev_attr_thermal_profile.attr,
	&dev_attr_thermal_profile_choices.attr,
	&dev_attr_fan_mode.attr,
	&dev_attr_cpu_fan_pwm.attr,
	&dev_attr_gpu_fan_pwm.attr,
	&dev_attr_battery_limiter.attr,
	&dev_attr_battery_calibration.attr,
	&dev_attr_usb_charging.attr,
	&dev_attr_lcd_override.attr,
	&dev_attr_boot_sound.attr,
	&dev_attr_four_zone_rgb.attr,
	&dev_attr_per_zone_rgb.attr,
	&dev_attr_wmi_raw_query.attr,
	&dev_attr_driver_version.attr,
	NULL,
};

ATTRIBUTE_GROUPS(helion_ec);

/* =========================================================================
 * Platform Driver Probe / Remove
 * ========================================================================= */

static void helion_probe_initial_state(struct helion_ec_data *data)
{
	enum helion_thermal_profile cur_prof;
	u16 val = 0;
	int i;

	mutex_lock(&data->wmi_lock);

	/* Defaults */
	data->thermal_profile = HELION_PROFILE_BALANCED;
	data->cpu_fan_mode = ACER_FAN_MODE_AUTO;
	data->gpu_fan_mode = ACER_FAN_MODE_AUTO;
	data->cpu_fan_pwm_pct = 0;
	data->gpu_fan_pwm_pct = 0;
	data->rgb.mode = HELION_RGB_STATIC;
	data->rgb.speed = 5;
	data->rgb.brightness = 80;
	data->rgb.direction = 1;
	data->rgb.r = 0xFF;
	data->rgb.g = 0x5A;
	data->rgb.b = 0x1F;
	for (i = 0; i < HELION_RGB_ZONES; i++) {
		data->rgb.zone_rgb[i][0] = 0xFF;
		data->rgb.zone_rgb[i][1] = 0x5A;
		data->rgb.zone_rgb[i][2] = 0x1F;
	}

	if (data->has_gaming_wmi) {
		if (!helion_gaming_get_misc(data,
					    ACER_WMID_MISC_SUPPORTED_PROFILES,
					    &val))
			data->supported_profiles_mask = val;

		helion_hw_get_thermal_profile(data, &cur_prof);

		if (!helion_gaming_get_misc(data, ACER_WMID_MISC_USB_CHARGING, &val))
			data->usb_charging = !!(val & 0xFF);

		if (!helion_gaming_get_misc(data, ACER_WMID_MISC_LCD_OVERRIDE, &val))
			data->lcd_override = !!(val & 0xFF);

		if (!helion_gaming_get_misc(data, ACER_WMID_MISC_BOOT_ANIMATION, &val))
			data->boot_sound = !!(val & 0xFF);

		helion_hw_get_four_zone_rgb(data);
	}

	if (data->has_battery_wmi)
		helion_hw_get_battery_health(data, NULL, NULL);

	mutex_unlock(&data->wmi_lock);
}

static int helion_ec_probe(struct platform_device *pdev)
{
	struct helion_ec_data *data;

	data = devm_kzalloc(&pdev->dev, sizeof(*data), GFP_KERNEL);
	if (!data)
		return -ENOMEM;

	data->dev = &pdev->dev;
	mutex_init(&data->wmi_lock);
	platform_set_drvdata(pdev, data);

	data->has_gaming_wmi = wmi_has_guid(HELION_WMI_GAMING_GUID);
	data->has_battery_wmi = wmi_has_guid(HELION_WMI_BATTERY_GUID);

	if (!data->has_gaming_wmi && !data->has_battery_wmi) {
		dev_err(&pdev->dev,
			"Neither Acer Gaming v4 nor BatteryControl WMI GUID found\n");
		return -ENODEV;
	}

	helion_probe_initial_state(data);

	/* Register hwmon device "helion_ec" */
	data->hwmon_dev = devm_hwmon_device_register_with_info(&pdev->dev,
							       HELION_MODULE_NAME,
							       data,
							       &helion_hwmon_chip_info,
							       NULL);
	if (IS_ERR(data->hwmon_dev)) {
		dev_warn(&pdev->dev, "Failed to register hwmon device: %ld\n",
			 PTR_ERR(data->hwmon_dev));
		data->hwmon_dev = NULL;
	}

	/* Register with Linux platform_profile subsystem */
	if (register_platform_profile && data->has_gaming_wmi) {
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)
		data->pprof_dev = devm_platform_profile_register(&pdev->dev,
								 HELION_DRIVER_NAME,
								 data,
								 &helion_pprof_ops);
		if (IS_ERR(data->pprof_dev)) {
			dev_warn(&pdev->dev,
				 "platform_profile registration skipped (%ld)\n",
				 PTR_ERR(data->pprof_dev));
			data->pprof_dev = NULL;
		} else {
			data->has_pprof = true;
		}
#else
		{
			int ret;

			legacy_pprof_data = data;
			set_bit(PLATFORM_PROFILE_LOW_POWER,
				helion_legacy_pprof_handler.choices);
			set_bit(PLATFORM_PROFILE_QUIET,
				helion_legacy_pprof_handler.choices);
			set_bit(PLATFORM_PROFILE_BALANCED,
				helion_legacy_pprof_handler.choices);
			set_bit(PLATFORM_PROFILE_BALANCED_PERFORMANCE,
				helion_legacy_pprof_handler.choices);
			set_bit(PLATFORM_PROFILE_PERFORMANCE,
				helion_legacy_pprof_handler.choices);

			ret = platform_profile_register(&helion_legacy_pprof_handler);
			if (ret) {
				dev_warn(&pdev->dev,
					 "platform_profile registration skipped (%d)\n",
					 ret);
				legacy_pprof_data = NULL;
			} else {
				data->has_pprof = true;
			}
		}
#endif
	}

	dev_info(&pdev->dev,
		 "HELION EC %s initialized (gaming_wmi=%d battery_wmi=%d pprof=%d raw_wmi=%d)\n",
		 HELION_DRIVER_VERSION, data->has_gaming_wmi,
		 data->has_battery_wmi, data->has_pprof, enable_raw_wmi);

	return 0;
}

static void helion_ec_remove(struct platform_device *pdev)
{
	struct helion_ec_data *data = platform_get_drvdata(pdev);

#if LINUX_VERSION_CODE < KERNEL_VERSION(6, 14, 0)
	if (data && data->has_pprof) {
		platform_profile_remove();
		legacy_pprof_data = NULL;
		data->has_pprof = false;
	}
#endif

	if (data)
		mutex_destroy(&data->wmi_lock);
}

static struct platform_driver helion_ec_driver = {
	.driver = {
		.name = HELION_DRIVER_NAME,
		.dev_groups = helion_ec_groups,
	},
	.probe = helion_ec_probe,
	.remove = helion_ec_remove,
};

static bool helion_is_acer_vendor(void)
{
	const char *vendor;

	if (dmi_match(DMI_SYS_VENDOR, "Acer"))
		return true;

	vendor = dmi_get_system_info(DMI_SYS_VENDOR);
	return vendor && strstr(vendor, "Acer") != NULL;
}

static int __init helion_ec_init(void)
{
	int ret;

	if (!force_phn16_73 && !dmi_check_system(helion_dmi_table)) {
		if (auto_probe_generic && helion_is_acer_vendor() &&
		    wmi_has_guid(HELION_WMI_GAMING_GUID)) {
			const char *product = dmi_get_system_info(DMI_PRODUCT_NAME);
			const char *board = dmi_get_system_info(DMI_BOARD_NAME);

			pr_info("matched generic Acer Gaming v4 WMI device (%s / %s)\n",
				product ? product : "unknown",
				board ? board : "unknown");
		} else {
			pr_info("Unsupported DMI/WMI hardware (use force_phn16_73=1 to override)\n");
			return -ENODEV;
		}
	}

	ret = platform_driver_register(&helion_ec_driver);
	if (ret)
		return ret;

	helion_pdev = platform_device_register_simple(HELION_DRIVER_NAME,
						      PLATFORM_DEVID_NONE,
						      NULL, 0);
	if (IS_ERR(helion_pdev)) {
		ret = PTR_ERR(helion_pdev);
		helion_pdev = NULL;
		platform_driver_unregister(&helion_ec_driver);
		return ret;
	}

	return 0;
}

static void __exit helion_ec_exit(void)
{
	if (helion_pdev) {
		platform_device_unregister(helion_pdev);
		helion_pdev = NULL;
	}
	platform_driver_unregister(&helion_ec_driver);
}

module_init(helion_ec_init);
module_exit(helion_ec_exit);

MODULE_AUTHOR("HELION Engineering");
MODULE_DESCRIPTION("Acer Predator & Nitro Gaming v4 Universal EC/WMI Hardware Control Driver");
MODULE_LICENSE("GPL");
MODULE_VERSION(HELION_DRIVER_VERSION);
MODULE_SOFTDEP("pre: wmi acer-wmi");

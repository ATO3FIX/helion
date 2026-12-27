---
name: Hardware Support Request
about: Request DMI quirk or ENE HID RGB support for another Acer Predator / Nitro model
title: "[Hardware] "
labels: hardware-support
---

### Laptop Details
Run these commands and paste the output below:

```bash
for f in sys_vendor product_name product_family board_name bios_version; do
  echo "$f: $(cat /sys/class/dmi/id/$f 2>/dev/null)"
done
ls -1 /sys/bus/wmi/devices/
for h in /sys/class/hidraw/hidraw*; do
  echo "=== $h ==="
  cat "$h/device/uevent" 2>/dev/null
done
```

### Paste Output Here
```text
(paste output)
```

### What Currently Works / Doesn't Work?
- [ ] Fan RPM / PWM control
- [ ] Thermal profiles (Quiet / Balanced / Performance / Turbo)
- [ ] Keyboard RGB (WMI vs ENE I2C-HID)
- [ ] 80% Battery Limiter / LCD Overdrive / USB Charging
- [ ] GPU Overclocking (NVML)

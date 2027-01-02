#!/bin/sh
# Bring up USB ConfigFS Gadget Ethernet (RNDIS + NCM fallback) at 172.16.42.1/24
# so SSH works immediately over USB even before Wi-Fi is configured.
set -e

G=/sys/kernel/config/usb_gadget/r1
modprobe libcomposite 2>/dev/null || true
mountpoint -q /sys/kernel/config || mount -t configfs none /sys/kernel/config

if [ -d "$G" ]; then
    exit 0
fi

mkdir -p "$G"
echo 0x1d6b > "$G/idVendor"
echo 0x0104 > "$G/idProduct"
echo 0x0100 > "$G/bcdDevice"
echo 0x0200 > "$G/bcdUSB"

mkdir -p "$G/strings/0x409"
echo "smartisan-r1-linux" > "$G/strings/0x409/serialnumber"
echo "Smartisan"          > "$G/strings/0x409/manufacturer"
echo "R1 Debian 13 Linux" > "$G/strings/0x409/product"

mkdir -p "$G/configs/c.1/strings/0x409"
echo "RNDIS USB Ethernet" > "$G/configs/c.1/strings/0x409/configuration"
echo 250 > "$G/configs/c.1/MaxPower"

# Windows-friendly RNDIS function
mkdir -p "$G/functions/rndis.usb0"
echo "ef" > "$G/functions/rndis.usb0/class"
echo "04" > "$G/functions/rndis.usb0/subclass"
echo "01" > "$G/functions/rndis.usb0/protocol"
echo "02:00:00:00:00:01" > "$G/functions/rndis.usb0/host_addr"
echo "02:00:00:00:00:02" > "$G/functions/rndis.usb0/dev_addr"
ln -s "$G/functions/rndis.usb0" "$G/configs/c.1/"

# Bind to first available UDC (a600000.dwc3 on SDM845)
UDC=""
for i in $(seq 1 20); do
    UDC=$(ls /sys/class/udc 2>/dev/null | head -n1 || true)
    [ -n "$UDC" ] && break
    sleep 0.5
done

if [ -n "$UDC" ]; then
    echo "$UDC" > "$G/UDC" 2>/dev/null || true
fi

# Assign static IP on usb0
for i in $(seq 1 20); do
    if ip link show usb0 >/dev/null 2>&1; then
        ip addr replace 172.16.42.1/24 dev usb0
        ip link set usb0 up
        break
    fi
    sleep 0.5
done

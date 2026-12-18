#!/usr/bin/env python3
"""Check initramfs firmware inventory and extracted probe error handling.

Run with Python 3 and a C compiler. Pass --modules BUILD_DIR to also check the
firmware metadata in built modules using modinfo. No modules are installed.
The probe test mocks USB and allocation, not kernel scheduling or hardware.
"""
from pathlib import Path
import argparse
import os
import re
import subprocess
import tempfile
import unittest

parser = argparse.ArgumentParser()
parser.add_argument("--modules", type=Path)
args, remaining = parser.parse_known_args()
ROOT = Path(__file__).resolve().parents[2]


def function(source, signature):
    start = source.index(signature)
    brace = source.index("{", start)
    end, depth = brace + 1, 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]


class FirmwareTests(unittest.TestCase):
    def test_declared_files_match_installed_inventory(self):
        expected = {p.relative_to(ROOT / "fw").as_posix()
                    for p in (ROOT / "fw").rglob("*") if p.is_file()}
        header = (ROOT / "drivers/aic8800/aicwf_firmware.h").read_text()
        declared = re.findall(r'MODULE_FIRMWARE\("([^"]+)"\)', header)
        self.assertEqual(len(declared), len(set(declared)))
        self.assertEqual(set(declared), expected)

    def test_pairing_id_count_is_bounded(self):
        source = (ROOT / "drivers/aic8800/aic_load_fw/aicwf_usb.c").read_text()
        parser = function(source, "static int get_paring_ids(")
        prelude = r'''
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#define MAX_PARING_IDS 8
#define printk(...) ((void)0)
static uint32_t rwnx_atoli(char *value) {
    return (uint32_t)strtoul(value, NULL, 16);
}
'''
        checks = r'''
int main(void) {
    uint32_t ids[9] = {0};
    ids[8] = 0xfeed;
    assert(get_paring_ids("", ids) == 0);
    assert(get_paring_ids("1234", ids) == 1 && ids[0] == 0x1234);
    assert(get_paring_ids("0001,0002,0003,0004,0005,0006,0007,0008", ids) == 8);
    assert(ids[0] == 1 && ids[7] == 8);
    assert(get_paring_ids("0001,0002,0003,0004,0005,0006,0007,0008,0009", ids) == -EINVAL);
    assert(ids[8] == 0xfeed);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="aic-paring-ids-test-") as temp:
            c_file = Path(temp) / "paring_ids.c"
            binary = Path(temp) / "paring_ids"
            c_file.write_text(prelude + parser + checks)

            subprocess.run([os.environ.get("CC", "cc"), "-std=gnu11", "-o",
                            str(binary), str(c_file)], check=True)
            subprocess.run([str(binary)], check=True)

    def test_bluetooth_config_values_are_bounded(self):
        source = (ROOT / "drivers/aic8800/aic_load_fw/aicbluetooth.c").read_text()
        find_tag = function(source, "static const char *aicbt_find_tag(")
        parse_value = function(source, "static int aicbt_parse_config_value(")
        parse_config = function(source, "void aicbt_parse_config(")
        prelude = r'''
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
#define RWNX_DBG(...) ((void)0)
#define AICWFDBG(...) ((void)0)
#define RWNX_FN_ENTRY_STR ""
#define LOGERROR 0
#define LOGINFO 0
#define AICBT_BTMODE_DEFAULT 0
#define AICBT_BTMODE_BT_ONLY_COANT 5
#define AICBT_BTPORT_DEFAULT 2
#define AICBT_BTPORT_UART 2
#define AICBT_UART_BAUD_115200 115200
#define AICBT_UART_BAUD_3_25M 3250000
#define AICBT_UART_BAUD_DEFAULT 1500000
#define AICBT_UART_FC_DEFAULT 1
#define AICBT_UART_FLOWCTRL_ENABLE 1
#define AICBT_LPM_ENABLE_DEFAULT 0
#define AICBT_TXPWR_LVL_DEFAULT 0x6020
struct device {};
struct aic_usb_dev { struct device *dev; int chipid; };
struct aicbt_info {
    u32 btmode, btport, uart_baud, uart_flowctrl, lpm_enable, txpwr_lvl;
};
static struct aicbt_info aicbt_info[1];
static const char *config_data;
static int config_size;
static int aic_load_firmware(u32 **buffer, const char *filename, struct device *dev) {
    *buffer = (u32 *)config_data;
    return config_size;
}
static void vfree(void *buffer) {}
static int kstrtou32(const char *text, unsigned int base, u32 *value) {
    char *end;
    unsigned long parsed;
    errno = 0;
    parsed = strtoul(text, &end, base);
    if (errno || end == text || *end != '\0' || parsed > UINT32_MAX)
        return -EINVAL;
    *value = (u32)parsed;
    return 0;
}
'''
        checks = r'''
static void parse_without_terminator(const char *data, size_t size) {
    char *buffer = malloc(size);
    struct aic_usb_dev usb = { .dev = NULL, .chipid = 0 };
    assert(buffer != NULL);
    memcpy(buffer, data, size);
    config_data = buffer;
    config_size = size;
    aicbt_parse_config(&usb, "aicbt.conf");
    free(buffer);
}
int main(void) {
    static const char valid[] = "TXPWR_LVL=00006020 # power level";
    static const char too_large[] = "TXPWR_LVL=FFFFFFFF";
    static const char value_at_eof[] = "TXPWR_LVL=F";
    static const char empty_at_eof[] = "TXPWR_LVL=";
    parse_without_terminator(valid, sizeof(valid) - 1);
    assert(aicbt_info[0].txpwr_lvl == 0x6020);
    parse_without_terminator(too_large, sizeof(too_large) - 1);
    assert(aicbt_info[0].txpwr_lvl == AICBT_TXPWR_LVL_DEFAULT);
    parse_without_terminator(value_at_eof, sizeof(value_at_eof) - 1);
    assert(aicbt_info[0].txpwr_lvl == 0xF);
    parse_without_terminator(empty_at_eof, sizeof(empty_at_eof) - 1);
    assert(aicbt_info[0].txpwr_lvl == AICBT_TXPWR_LVL_DEFAULT);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="aic-bt-config-test-") as temp:
            c_file = Path(temp) / "bt_config.c"
            binary = Path(temp) / "bt_config"
            c_file.write_text(prelude + find_tag + parse_value + parse_config + checks)

            subprocess.run([os.environ.get("CC", "cc"), "-std=gnu11", "-o",
                            str(binary), str(c_file)], check=True)
            subprocess.run([str(binary)], check=True)

    @unittest.skipUnless(args.modules, "pass --modules to inspect built modules")
    def test_built_modules_declare_installed_files(self):
        expected = {p.relative_to(ROOT / "fw").as_posix()
                    for p in (ROOT / "fw").rglob("*") if p.is_file()}
        for name in ("aic_load_fw", "aic8800_fdrv"):
            with self.subTest(module=name):
                module = args.modules / name / (name + ".ko")
                declared = subprocess.check_output(
                    ["modinfo", "-F", "firmware", str(module)], text=True).splitlines()
                self.assertEqual(set(declared), expected)

    def test_probe_errors_and_intentional_reenumeration(self):
        source = (ROOT / "drivers/aic8800/aic_load_fw/aicwf_usb.c").read_text()
        probe = function(source, "static int aicwf_usb_probe(")
        # The real post-allocation probe and cleanup, with allocations supplied
        # by the fixture, exercises the actual failure labels and return value.
        body = probe[probe.index("ret = aicwf_bus_start(bus_if);"):probe.rfind("}")]
        prelude = r'''
#include <assert.h>
#include <stdbool.h>
#include <errno.h>
#include <stddef.h>
#define USB_SPEED_HIGH 2
#define USB_SPEED_SUPER 3
#define PRODUCT_ID_AIC8801 1
#define PRODUCT_ID_AIC8800D81 2
#define PRODUCT_ID_AIC8800D81X2 3
#define PRODUCT_ID_AIC8800D89X2 4
#define usb_err(...) ((void)0)
#define printk(...) ((void)0)
#define kfree(...) ((void)0)
struct usb_device { int speed; };
struct aic_usb_dev { int chipid; bool app_cmp; void *rx_priv; };
static int config_result, download_result, cleanup, downloads, reboots, fw_loaded;
static struct aic_usb_dev device;
static struct usb_device usb_device;
static int aicwf_bus_start(void *bus) { return 0; }
static void aic_bt_platform_init(struct aic_usb_dev *dev) {}
static void system_reboot(struct aic_usb_dev *dev) { reboots++; }
static void rwnx_send_reboot(struct aic_usb_dev *dev) { reboots++; }
static int system_config(struct aic_usb_dev *dev) { return config_result; }
static int aicfw_download_fw(struct aic_usb_dev *dev) { downloads++; return download_result; }
static void aicwf_bus_deinit(void *dev) { cleanup++; }
static void aicwf_rx_deinit(void *dev) {}
static void aicwf_usb_deinit(void *dev) {}
static void usb_set_intfdata(void *intf, void *data) {}
static int probe(void) {
    int ret = 0;
    struct aic_usb_dev *usb_dev = &device;
    struct usb_device *usb = &usb_device;
    void *bus_if = NULL, *dev = NULL, *intf = NULL;
'''
        checks = r'''
}
static void setup(void) {
    config_result = download_result = cleanup = downloads = reboots = fw_loaded = 0;
    device.chipid = 0; device.app_cmp = false; usb_device.speed = USB_SPEED_HIGH;
}
int main(void) {
    setup(); assert(probe() == 0 && device.app_cmp && fw_loaded && downloads == 1);
    setup(); config_result = -EIO;
    assert(probe() == -EIO && cleanup == 1 && downloads == 0 && !fw_loaded);
    setup(); config_result = 1;
    assert(probe() == -EIO && cleanup == 1 && downloads == 0);
    setup(); download_result = -ENOMEM;
    assert(probe() == -ENOMEM && cleanup == 1 && !device.app_cmp && !fw_loaded);
    setup(); download_result = 1; assert(probe() == -EIO && cleanup == 1);
    setup(); device.chipid = PRODUCT_ID_AIC8800D81;
    assert(probe() == 0 && reboots == 1 && cleanup == 1 && downloads == 0);
    setup(); usb_device.speed = 1;
    assert(probe() == 0 && reboots == 1 && cleanup == 1 && downloads == 0);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="aic-firmware-test-") as temp:
            c_file = Path(temp) / "probe.c"
            binary = Path(temp) / "probe"
            c_file.write_text(prelude + body + checks)
            subprocess.run([os.environ.get("CC", "cc"), "-std=gnu11", "-o",
                            str(binary), str(c_file)], check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main(argv=[__file__] + remaining)


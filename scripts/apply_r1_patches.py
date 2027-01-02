#!/usr/bin/env python3
"""Apply Smartisan R1 (trident) Linux 7.1 kernel patches (Golden v7.2):
1. Audio fixes:
   - Fix qcom-ngd-ctrl PDR/workqueue race so SLIMbus & WCD9340 enumerate reliably when ADSP is already up
   - Disable gpi_dma0 & delete dmas/dma-names on i2c3/i2c12 (FIFO mode); keep gpi_dma1 enabled for i2c14 (a98000.i2c has FIFO_IF_DISABLE=1)
   - Hold gpio69 (ig_iovadd_enable) + gpio8 (ig_reset) HIGH and keep vreg_l21a_2p95 always-on so intelligo@5d does not clamp i2c-12 low
   - Fix QUATERNARY_MI2S RX/TX sd-lines (RX=0, TX=1 per factory dtbo)
   - Enable stereo dual MAX98927 (Left @ 0x39 + Right @ 0x3a) with sound-name-prefix
   - Fix HDMI/DP stereo TV audio (.hw_params in drm_hdmi_audio_helper, q6afe-dai hw_free, q6asm-dai queue_ptr) and return -ENODEV in dp_audio_prepare when unplugged to avoid 15s ADSP boot stall
2. USB-C DisplayPort Alt Mode + Dock USB Host + Blind CC1/CC2 Plug-in:
   - Extend tusb1046.c with ti,tusb544 support matching Smartisan R1 production hardware calibration:
     gpio103(uart-sel)=1, pm8998_17(mic-sel)=0, pmi8998_10(usbc-asel)=0, gpio51=0 + gpio88=1,
     gpio86=1 + gpio87=1, vddio=vreg_l14a_1p88, DP EQ registers (0x0C/0x10/0x11) WITHOUT writing
     0x22=0x84 (which soft-resets the TUSB1044/544 silicon!), and state caching so IRQ_HPD skips redundant I2C writes
   - Fix displayport.c dp_altmode_configured() to route mux BEFORE firing HPD=1 (keeping upstream Pin D multi-function preference so docks get 2-lane DP + USB Host while pure 4K60 monitors still get 4-lane Pin C)
   - Fix phy-qcom-qmp-combo.c USB3 PCS SW_PWRDN restore + retry loop across dwc3_core_soft_reset() PHYSOFTRST window + idempotent pipe_clk tracking (eliminates phy init timeout, pipe_clk double-disable WARN, and xHCI MFINDEX=0 lockup)
   - Fix usb_1_qmpphy vdda-phy/vdda-pll supply mapping and remove bogus qcom,snps-dwc3 compatible on &usb_1
   - Add PMI8998 SMB2 Type-C + PDPHY TCPM backend to qcom_pmic_tcpm
3. Display/Touch/Thermals/RTC stability:
   - Fix pmi8998_wled qcom,enabled-strings from <0 1 2> to <1 2 3> matching factory dtbo led-strings-list = [01 02 03] & ABL (eliminates 31,730/s wled_ovp_irq 68% CPU0 storm, 61C heat, and lights all 3 physical LED strings)
   - Fix SDM845 DPU 4.0 video-mode CTL_FLUSH zombie bits (e.g. LM_1 = 0x80) left by dpu_encoder_helper_phys_cleanup() after INTF timing stop, and match wait_for_commit_done() mask to vblank_irq pending_flush (restores smooth 60 FPS TV output with zero vblank timeouts and zero taskbar flicker)
   - Keep vreg_l14a_1p88 always-on (shared by panel & TUSB544) while keeping stock early touchscreen@4b probe (guaranteed touch registration on every cold boot)
   - Remove allow-set-time from &pm8998_rtc to stop 5,000 lines/hour TZ-blocked SPMI 0x6046 write spam
   - Fix cont_splash_mem no-map & pmi8998_wled duplicate num-strings boot warnings
   - Replace bogus OnePlus 6 alert-slider with real Smartisan R1 Idea Pills key (gpio37)
"""
import pathlib
import shutil
import sys

KDIR = pathlib.Path(sys.argv[1])
SDIR = pathlib.Path(__file__).resolve().parent


def replace_once(path: pathlib.Path, old: str, new: str, label: str):
    txt = path.read_text(encoding="utf-8")
    cnt = txt.count(old)
    if cnt != 1:
        raise RuntimeError(f"[{label}] expected 1 occurrence in {path}, found {cnt}")
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print(f"PATCHED [{label}] -> {path.relative_to(KDIR)}")


def patch_tusb544():
    p = KDIR / "drivers/usb/typec/mux/tusb1046.c"
    txt = p.read_text(encoding="utf-8")

    # Add gpio/regulator headers & TUSB544 registers
    replace_once(
        p,
        '#include <linux/mutex.h>\n\n#define TUSB1046_REG_GENERAL 0xa\n\n/* General register bits */\n#define TUSB1046_GENERAL_FLIPSEL BIT(2)\n#define TUSB1046_GENERAL_CTLSEL  GENMASK(1, 0)',
        '''#include <linux/mutex.h>
#include <linux/gpio/consumer.h>
#include <linux/regulator/consumer.h>

#define TUSB1046_REG_GENERAL 0xa
#define TUSB544_REG_GENERAL6 0x0c
#define TUSB544_REG_DP_EQ0   0x10
#define TUSB544_REG_DP_EQ1   0x11
#define TUSB544_REG_DP_AUX   0x13
#define TUSB544_REG_USB_EQ0  0x20
#define TUSB544_REG_USB_EQ1  0x21
#define TUSB544_REG_USB_CFG0 0x22
#define TUSB544_REG_USB_CFG1 0x23

/* General register bits */
#define TUSB544_GENERAL_EQ_OVR    BIT(4)
#define TUSB544_GENERAL_HPDIN_OVR BIT(3)
#define TUSB1046_GENERAL_FLIPSEL  BIT(2)
#define TUSB1046_GENERAL_CTLSEL   GENMASK(1, 0)

/* TUSB544 AUX/SBU override bits (SLLSEZ0E table 18/19, verified on Smartisan R1) */
#define TUSB544_AUX_SBU_OVR_MASK  GENMASK(5, 4)
#define TUSB544_AUX_SBU_OVR_NONE  0x00
#define TUSB544_AUX_SBU_OVR_CC1   0x10
#define TUSB544_AUX_SBU_OVR_CC2   0x20''',
        "tusb544-regs",
    )

    replace_once(
        p,
        '''struct tusb1046_priv {
\tstruct i2c_client *client;
\tstruct typec_switch_dev *sw;
\tstruct typec_mux_dev *mux;

\t/* Lock General register during accesses */
\tstruct mutex general_reg_lock;
};''',
        '''struct tusb1046_priv {
\tstruct i2c_client *client;
\tstruct typec_switch_dev *sw;
\tstruct typec_mux_dev *mux;
\tstruct gpio_desc *dvdd_en;
\tstruct gpio_desc *dp_sw;
\tstruct gpio_desc *uart_sel;
\tstruct gpio_desc *mic_sel;
\tstruct gpio_desc *usbc_asel;
\tstruct gpio_desc *aux_sel;
\tstruct gpio_desc *ti_aux_sel;
\tstruct gpio_desc *ti_aux_oe;
\tbool is_tusb544;
\tenum typec_orientation orientation;
\tunsigned long mode;
\tint cc1_aux_sel;
\tint cc1_ti_aux_sel;
\tint cc1_aux_ovr;
\tint cc1_flip;
\tbool applied;
\tu8 last_ctl;
\tu8 last_aux;
\tint last_aux_sel;
\tint last_ti_aux_sel;

\t/* Lock General register during accesses */
\tstruct mutex general_reg_lock;
};

static void tusb544_apply_dp_eq_locked(struct i2c_client *client)
{
\t/*
\t * Smartisan R1 production DP trace EQ tuning (0x0C, 0x10, 0x11).
\t * NOTE: Do NOT write 0x22=0x84 on this TUSB1044/544 silicon: bit 7 of
\t * 0x22 soft-resets the chip back to defaults (0x0A=0x01, 0x13=0x00)!
\t */
\ti2c_smbus_write_byte_data(client, TUSB544_REG_GENERAL6, 0x60);
\ti2c_smbus_write_byte_data(client, TUSB544_REG_DP_EQ0,   0x99);
\ti2c_smbus_write_byte_data(client, TUSB544_REG_DP_EQ1,   0x99);
}

static int tusb544_apply_locked(struct tusb1046_priv *priv)
{
\tstruct i2c_client *client = priv->client;
\tstruct device *dev = &client->dev;
\tbool flipped = (priv->orientation == TYPEC_ORIENTATION_REVERSE);
\tbool is_dp = false;
\tint ctl, aux, ret;
\tint want_aux_sel, want_ti_aux_sel;
\tu8 mode_bits;

\tswitch (priv->mode) {
\tcase TYPEC_DP_STATE_C:
\tcase TYPEC_DP_STATE_E:
\t\tmode_bits = TUSB1046_CTLSEL_4LANE_DP;
\t\tis_dp = true;
\t\tbreak;
\tcase TYPEC_DP_STATE_D:
\t\tmode_bits = TUSB1046_CTLSEL_USB3_AND_2LANE_DP;
\t\tis_dp = true;
\t\tbreak;
\tcase TYPEC_STATE_USB:
\t\tmode_bits = TUSB1046_CTLSEL_USB3;
\t\tbreak;
\tcase TYPEC_STATE_SAFE:
\tdefault:
\t\tmode_bits = TUSB1046_CTLSEL_DISABLED;
\t\tbreak;
\t}

\tctl = i2c_smbus_read_byte_data(client, TUSB1046_REG_GENERAL);
\tif (ctl < 0)
\t\treturn ctl;
\taux = i2c_smbus_read_byte_data(client, TUSB544_REG_DP_AUX);
\tif (aux < 0)
\t\treturn aux;

\tctl &= ~(TUSB544_GENERAL_EQ_OVR | TUSB544_GENERAL_HPDIN_OVR |
\t\t TUSB1046_GENERAL_FLIPSEL | TUSB1046_GENERAL_CTLSEL);
\tctl |= TUSB544_GENERAL_EQ_OVR | mode_bits;
\tif (flipped || (is_dp && priv->cc1_flip))
\t\tctl |= TUSB1046_GENERAL_FLIPSEL;
\tif (is_dp)
\t\tctl |= TUSB544_GENERAL_HPDIN_OVR;

\taux &= ~TUSB544_AUX_SBU_OVR_MASK;
\tif (is_dp)
\t\taux |= flipped ? TUSB544_AUX_SBU_OVR_CC2 : (priv->cc1_aux_ovr & TUSB544_AUX_SBU_OVR_MASK);

\twant_ti_aux_sel = flipped ? 1 : priv->cc1_ti_aux_sel;
\twant_aux_sel = flipped ? 0 : priv->cc1_aux_sel;

\tif (priv->applied && priv->last_ctl == (u8)ctl && priv->last_aux == (u8)aux &&
\t    priv->last_aux_sel == want_aux_sel && priv->last_ti_aux_sel == want_ti_aux_sel)
\t\treturn 0;

\tdev_info(dev, "tusb544 route: mode=%lu flipped=%d ctl=0x%02x aux=0x%02x\\n",
\t\t priv->mode, flipped, ctl, aux);

\t/*
\t * Smartisan R1 DVT2/MP Type-C switch states (verified from official kernel):
\t * - uart_sel (gpio103) = 1: disable UART on Type-C connector
\t * - mic_sel (pm8998 gpio17) = 0: disable analog MIC switch on SBU
\t * - usbc_asel (pmi8998 gpio10) = 0: route USB D+/D- (not analog audio)
\t * - aux_sel (gpio51) = 0 & dp_sw (gpio88) = 1: FSA850 SBU switch Hi-Z
\t * - ti_aux_oe (gpio87) = 1: external SBU switch disabled (TUSB544 handles SBU)
\t */
\tif (priv->uart_sel)
\t\tgpiod_set_value_cansleep(priv->uart_sel, 1);
\tif (priv->mic_sel)
\t\tgpiod_set_value_cansleep(priv->mic_sel, 0);
\tif (priv->usbc_asel)
\t\tgpiod_set_value_cansleep(priv->usbc_asel, 0);
\tif (priv->dp_sw)
\t\tgpiod_set_value_cansleep(priv->dp_sw, 1);
\tif (priv->ti_aux_oe)
\t\tgpiod_set_value_cansleep(priv->ti_aux_oe, 1);
\tif (priv->ti_aux_sel)
\t\tgpiod_set_value_cansleep(priv->ti_aux_sel, want_ti_aux_sel);
\tif (priv->aux_sel)
\t\tgpiod_set_value_cansleep(priv->aux_sel, want_aux_sel);

\tif (is_dp) {
\t\tret = i2c_smbus_write_byte_data(client, TUSB1046_REG_GENERAL, ctl);
\t\tif (ret)
\t\t\treturn ret;
\t\ttusb544_apply_dp_eq_locked(client);
\t\tret = i2c_smbus_write_byte_data(client, TUSB544_REG_DP_AUX, aux);
\t} else {
\t\t/* Revert AUX override first before clearing FLIPSEL/mode */
\t\tret = i2c_smbus_write_byte_data(client, TUSB544_REG_DP_AUX, aux);
\t\tif (ret)
\t\t\treturn ret;
\t\tret = i2c_smbus_write_byte_data(client, TUSB1046_REG_GENERAL, ctl);
\t\tif (!ret)
\t\t\ttusb544_apply_dp_eq_locked(client);
\t}

\tif (!ret) {
\t\tpriv->applied = true;
\t\tpriv->last_ctl = (u8)ctl;
\t\tpriv->last_aux = (u8)aux;
\t\tpriv->last_aux_sel = want_aux_sel;
\t\tpriv->last_ti_aux_sel = want_ti_aux_sel;
\t}
\treturn ret;
}

static ssize_t tusb544_cc1_show(struct device *dev,
\t\t\t\tstruct device_attribute *attr, char *buf)
{
\tstruct tusb1046_priv *priv = dev_get_drvdata(dev);

\treturn sysfs_emit(buf, "aux_sel=%d ti_aux_sel=%d aux_ovr=0x%02x flip=%d\\n",
\t\t\t  priv->cc1_aux_sel, priv->cc1_ti_aux_sel,
\t\t\t  priv->cc1_aux_ovr, priv->cc1_flip);
}

static ssize_t tusb544_cc1_store(struct device *dev,
\t\t\t\t struct device_attribute *attr,
\t\t\t\t const char *buf, size_t count)
{
\tstruct tusb1046_priv *priv = dev_get_drvdata(dev);
\tint a, t, o, f;

\tif (sscanf(buf, "%d %d %i %d", &a, &t, &o, &f) != 4)
\t\treturn -EINVAL;
\tmutex_lock(&priv->general_reg_lock);
\tpriv->cc1_aux_sel = !!a;
\tpriv->cc1_ti_aux_sel = !!t;
\tpriv->cc1_aux_ovr = o & TUSB544_AUX_SBU_OVR_MASK;
\tpriv->cc1_flip = !!f;
\tpriv->applied = false;
\ttusb544_apply_locked(priv);
\tmutex_unlock(&priv->general_reg_lock);
\treturn count;
}
static DEVICE_ATTR_RW(tusb544_cc1);''',
        "tusb544-priv",
    )

    replace_once(
        p,
        '''\tmutex_lock(&priv->general_reg_lock);

\tval = i2c_smbus_read_byte_data(client, TUSB1046_REG_GENERAL);
\tif (val < 0) {
\t\tdev_err(dev, "failed to read ctlsel status, err %d\\n", val);
\t\tret = val;
\t\tgoto out_unlock;
\t}''',
        '''\tmutex_lock(&priv->general_reg_lock);

\tif (priv->is_tusb544) {
\t\tpriv->mode = state->mode;
\t\tret = tusb544_apply_locked(priv);
\t\tgoto out_unlock;
\t}

\tval = i2c_smbus_read_byte_data(client, TUSB1046_REG_GENERAL);
\tif (val < 0) {
\t\tdev_err(dev, "failed to read ctlsel status, err %d\\n", val);
\t\tret = val;
\t\tgoto out_unlock;
\t}''',
        "tusb544-mux-set",
    )

    replace_once(
        p,
        '''\tmutex_lock(&priv->general_reg_lock);

\tval = i2c_smbus_read_byte_data(client, TUSB1046_REG_GENERAL);
\tif (val < 0) {
\t\tdev_err(dev, "failed to read flipsel status, err %d\\n", val);
\t\tret = val;
\t\tgoto out_unlock;
\t}''',
        '''\tmutex_lock(&priv->general_reg_lock);

\tif (priv->is_tusb544) {
\t\tpriv->orientation = orientation;
\t\tret = tusb544_apply_locked(priv);
\t\tgoto out_unlock;
\t}

\tval = i2c_smbus_read_byte_data(client, TUSB1046_REG_GENERAL);
\tif (val < 0) {
\t\tdev_err(dev, "failed to read flipsel status, err %d\\n", val);
\t\tret = val;
\t\tgoto out_unlock;
\t}''',
        "tusb544-switch-set",
    )

    replace_once(
        p,
        '''\tpriv->client = client;

\tmutex_init(&priv->general_reg_lock);''',
        '''\tpriv->client = client;
\tpriv->is_tusb544 = of_device_is_compatible(dev->of_node, "ti,tusb544");
\tpriv->mode = TYPEC_STATE_USB;
\tpriv->orientation = TYPEC_ORIENTATION_NORMAL;
\tpriv->cc1_aux_sel = 0;
\tpriv->cc1_ti_aux_sel = 1;
\tpriv->cc1_aux_ovr = TUSB544_AUX_SBU_OVR_CC1;
\tpriv->cc1_flip = 0;
\tif (priv->is_tusb544) {
\t\tret = devm_regulator_get_enable_optional(dev, "vddio");
\t\tif (ret && ret != -ENODEV)
\t\t\treturn dev_err_probe(dev, ret, "failed to enable vddio\\n");
\t\tpriv->dvdd_en = devm_gpiod_get_optional(dev, "dvdd-en", GPIOD_OUT_HIGH);
\t\tif (IS_ERR(priv->dvdd_en))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->dvdd_en),
\t\t\t\t\t     "failed to get dvdd-en gpio\\n");
\t\tpriv->dp_sw = devm_gpiod_get_optional(dev, "dp-sw", GPIOD_OUT_HIGH);
\t\tif (IS_ERR(priv->dp_sw))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->dp_sw),
\t\t\t\t\t     "failed to get dp-sw gpio\\n");
\t\tpriv->uart_sel = devm_gpiod_get_optional(dev, "uart-sel", GPIOD_OUT_HIGH);
\t\tif (IS_ERR(priv->uart_sel))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->uart_sel),
\t\t\t\t\t     "failed to get uart-sel gpio\\n");
\t\tpriv->mic_sel = devm_gpiod_get_optional(dev, "mic-sel", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->mic_sel))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->mic_sel),
\t\t\t\t\t     "failed to get mic-sel gpio\\n");
\t\tpriv->usbc_asel = devm_gpiod_get_optional(dev, "usbc-asel", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->usbc_asel))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->usbc_asel),
\t\t\t\t\t     "failed to get usbc-asel gpio\\n");
\t\tpriv->aux_sel = devm_gpiod_get_optional(dev, "aux-sel", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->aux_sel))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->aux_sel),
\t\t\t\t\t     "failed to get aux-sel gpio\\n");
\t\tpriv->ti_aux_sel = devm_gpiod_get_optional(dev, "ti-aux-sel", GPIOD_OUT_HIGH);
\t\tif (IS_ERR(priv->ti_aux_sel))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->ti_aux_sel),
\t\t\t\t\t     "failed to get ti-aux-sel gpio\\n");
\t\tpriv->ti_aux_oe = devm_gpiod_get_optional(dev, "ti-aux-oe", GPIOD_OUT_HIGH);
\t\tif (IS_ERR(priv->ti_aux_oe))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->ti_aux_oe),
\t\t\t\t\t     "failed to get ti-aux-oe gpio\\n");
\t\ttusb544_apply_dp_eq_locked(client);
\t\tdev_set_drvdata(dev, priv);
\t\tif (device_create_file(dev, &dev_attr_tusb544_cc1))
\t\t\tdev_warn(dev, "failed to create tusb544_cc1 sysfs\\n");
\t\tdev_info(dev, "TI TUSB544 Type-C DisplayPort redriver/mux ready\\n");
\t}

\tmutex_init(&priv->general_reg_lock);''',
        "tusb544-probe",
    )

    replace_once(
        p,
        '''static const struct of_device_id tusb1046_match_table[] = {
\t{.compatible = "ti,tusb1046"},
\t{},
};''',
        '''static const struct of_device_id tusb1046_match_table[] = {
\t{.compatible = "ti,tusb1046"},
\t{.compatible = "ti,tusb544"},
\t{},
};
MODULE_DEVICE_TABLE(of, tusb1046_match_table);''',
        "tusb544-of-table",
    )


def patch_pmi8998_tcpm():
    dst = KDIR / "drivers/usb/typec/tcpm/qcom/qcom_pmic_typec_port_pmi8998.c"
    shutil.copyfile(SDIR / "qcom_pmic_typec_port_pmi8998.c", dst)
    print(f"COPIED -> {dst.relative_to(KDIR)}")

    # Add object to Makefile
    mk = KDIR / "drivers/usb/typec/tcpm/qcom/Makefile"
    replace_once(
        mk,
        "\t\t\t\t\t   qcom_pmic_typec_port.o \\",
        "\t\t\t\t\t   qcom_pmic_typec_port.o \\\n\t\t\t\t\t   qcom_pmic_typec_port_pmi8998.o \\",
        "pmi8998-tcpm-makefile",
    )

    # Declare probe prototype in qcom_pmic_typec_port.h
    ph = KDIR / "drivers/usb/typec/tcpm/qcom/qcom_pmic_typec_port.h"
    replace_once(
        ph,
        "#endif /* __QCOM_PMIC_TYPE_C_PORT_H__ */",
        '''int qcom_pmic_typec_port_pmi8998_probe(struct platform_device *pdev,
\t\t\t\t       struct pmic_typec *tcpm,
\t\t\t\t       struct regmap *regmap,
\t\t\t\t       u32 base);

#endif /* __QCOM_PMIC_TYPE_C_PORT_H__ */''',
        "pmi8998-tcpm-port-h",
    )

    # Wire qcom,pmi8998-tcpm-typec in qcom_pmic_typec.c
    tc = KDIR / "drivers/usb/typec/tcpm/qcom/qcom_pmic_typec.c"
    replace_once(
        tc,
        '''struct pmic_typec_resources {
\tconst struct pmic_typec_pdphy_resources\t*pdphy_res;
\tconst struct pmic_typec_port_resources\t*port_res;
};''',
        '''struct pmic_typec_resources {
\tconst struct pmic_typec_pdphy_resources\t*pdphy_res;
\tconst struct pmic_typec_port_resources\t*port_res;
\tbool\t\t\t\t\tis_pmi8998;
};''',
        "pmi8998-tcpm-struct",
    )

    replace_once(
        tc,
        '''\tret = qcom_pmic_typec_port_probe(pdev, tcpm,
\t\t\t\t\t res->port_res, regmap, base);''',
        '''\tif (res->is_pmi8998)
\t\tret = qcom_pmic_typec_port_pmi8998_probe(pdev, tcpm, regmap, base);
\telse
\t\tret = qcom_pmic_typec_port_probe(pdev, tcpm,
\t\t\t\t\t\t res->port_res, regmap, base);''',
        "pmi8998-tcpm-dispatch",
    )

    replace_once(
        tc,
        '''static const struct of_device_id qcom_pmic_typec_table[] = {
\t{ .compatible = "qcom,pm8150b-typec", .data = &pm8150b_typec_res },
\t{ .compatible = "qcom,pmi632-typec", .data = &pmi632_typec_res },
\t{ }
};''',
        '''static const struct pmic_typec_resources pmi8998_typec_res = {
\t.pdphy_res = &pm8150b_pdphy_res,
\t.is_pmi8998 = true,
};

static const struct of_device_id qcom_pmic_typec_table[] = {
\t{ .compatible = "qcom,pm8150b-typec", .data = &pm8150b_typec_res },
\t{ .compatible = "qcom,pmi632-typec", .data = &pmi632_typec_res },
\t{ .compatible = "qcom,pmi8998-tcpm-typec", .data = &pmi8998_typec_res },
\t{ }
};''',
        "pmi8998-tcpm-of-table",
    )


def patch_slim_ngd():
    p = KDIR / "drivers/slimbus/qcom-ngd-ctrl.c"

    # Remove INIT_WORK from child probe (moved to ctrl probe before SSR/PDR registration)
    replace_once(
        p,
        '''\tINIT_WORK(&ctrl->m_work, qcom_slim_ngd_master_worker);
\tINIT_WORK(&ctrl->ngd_up_work, qcom_slim_ngd_up_worker);
\tctrl->mwq = create_singlethread_workqueue("ngd_master");''',
        '''\tctrl->mwq = create_singlethread_workqueue("ngd_master");''',
        "slim-ngd-rm-late-init-work",
    )

    # Initialize work structs before registering SSR notifier
    replace_once(
        p,
        '''\tctrl->nb.notifier_call = qcom_slim_ngd_ssr_notify;
\tctrl->notifier = qcom_register_ssr_notifier("lpass", &ctrl->nb);''',
        '''\tINIT_WORK(&ctrl->m_work, qcom_slim_ngd_master_worker);
\tINIT_WORK(&ctrl->ngd_up_work, qcom_slim_ngd_up_worker);

\tctrl->nb.notifier_call = qcom_slim_ngd_ssr_notify;
\tctrl->notifier = qcom_register_ssr_notifier("lpass", &ctrl->nb);''',
        "slim-ngd-early-init-work",
    )

    # Register PDR lookup only AFTER qcom_slim_ngd child device & QMI/mwq are fully initialized
    replace_once(
        p,
        '''\tpds = pdr_add_lookup(ctrl->pdr, "avs/audio", "msm/adsp/audio_pd");
\tif (IS_ERR(pds) && PTR_ERR(pds) != -EALREADY) {
\t\tret = dev_err_probe(dev, PTR_ERR(pds), "pdr add lookup failed\\n");
\t\tgoto err_pdr_lookup;
\t}

\tplatform_driver_register(&qcom_slim_ngd_driver);
\treturn of_qcom_slim_ngd_register(dev, ctrl);''',
        '''\tplatform_driver_register(&qcom_slim_ngd_driver);
\tret = of_qcom_slim_ngd_register(dev, ctrl);
\tif (ret) {
\t\tplatform_driver_unregister(&qcom_slim_ngd_driver);
\t\tgoto err_pdr_lookup;
\t}

\tpds = pdr_add_lookup(ctrl->pdr, "avs/audio", "msm/adsp/audio_pd");
\tif (IS_ERR(pds) && PTR_ERR(pds) != -EALREADY) {
\t\tret = dev_err_probe(dev, PTR_ERR(pds), "pdr add lookup failed\\n");
\t\tplatform_driver_unregister(&qcom_slim_ngd_driver);
\t\tgoto err_pdr_lookup;
\t}

\treturn 0;''',
        "slim-ngd-defer-pdr-lookup",
    )


def patch_dp_altmode():
    p = KDIR / "drivers/usb/typec/altmodes/displayport.c"

    # Route Type-C mux (TUSB544 + QMPPHY) BEFORE signaling HPD=1 to msm_dp.
    # Keep upstream Pin Assignment selection so multi-function docks negotiate Pin D
    # (2-lane DP 1080p60/4K30 + USB 3.0 + USB 2.0 Host) while pure 4K60 monitors get Pin C.
    replace_once(
        p,
        '''static int dp_altmode_configured(struct dp_altmode *dp)
{
\tsysfs_notify(&dp->alt->dev.kobj, "displayport", "configuration");
\tsysfs_notify(&dp->alt->dev.kobj, "displayport", "pin_assignment");
\t/*
\t * If the DFP_D/UFP_D sends a change in HPD when first notifying the
\t * DisplayPort driver that it is connected, then we wait until
\t * configuration is complete to signal HPD.
\t */
\tif (dp->pending_hpd) {
\t\tdrm_connector_oob_hotplug_event(dp->connector_fwnode,
\t\t\t\t\t\tconnector_status_connected);
\t\tsysfs_notify(&dp->alt->dev.kobj, "displayport", "hpd");
\t\tdp->pending_hpd = false;
\t\tif (dp->pending_irq_hpd) {
\t\t\tdp->irq_hpd_count++;
\t\t\tsysfs_notify(&dp->alt->dev.kobj, "displayport", "irq_hpd");
\t\t\tdp->pending_irq_hpd = false;
\t\t}
\t}

\treturn dp_altmode_notify(dp);
}''',
        '''static int dp_altmode_configured(struct dp_altmode *dp)
{
\tint ret;

\tsysfs_notify(&dp->alt->dev.kobj, "displayport", "configuration");
\tsysfs_notify(&dp->alt->dev.kobj, "displayport", "pin_assignment");

\t/* Route external mux/redriver (TUSB544) and QMPPHY BEFORE asserting HPD to DRM */
\tret = dp_altmode_notify(dp);

\t/*
\t * If the DFP_D/UFP_D sends a change in HPD when first notifying the
\t * DisplayPort driver that it is connected, then we wait until
\t * configuration and mux routing are complete to signal HPD.
\t */
\tif (dp->pending_hpd) {
\t\tdrm_connector_oob_hotplug_event(dp->connector_fwnode,
\t\t\t\t\t\tconnector_status_connected);
\t\tsysfs_notify(&dp->alt->dev.kobj, "displayport", "hpd");
\t\tdp->pending_hpd = false;
\t\tif (dp->pending_irq_hpd) {
\t\t\tdp->irq_hpd_count++;
\t\t\tsysfs_notify(&dp->alt->dev.kobj, "displayport", "irq_hpd");
\t\t\tdp->pending_irq_hpd = false;
\t\t}
\t}

\treturn ret;
}''',
        "dp-altmode-notify-before-hpd",
    )


def patch_qmp_combo_usb_fix():
    """Fix QMP combo PHY USB3 init timeout & pipe_clk double-disable WARN.

    1. During Type-C DR_SWAP (Device -> Host), dwc3_core_soft_reset() asserts
       GUSB3PIPECTL_PHYSOFTRST for ~50ms at the exact moment dp_altmode triggers
       qmp_combo_typec_mux_set(). The 10ms PHY_INIT_COMPLETE_TIMEOUT expired while
       PHYSOFTRST was still held, disabling gcc_usb3_prim_phy_pipe_clk and freezing
       xHCI MFINDEX=0 (so no USB 2.0/3.0 dock devices could enumerate).
       Fix: restore SW_PWRDN, cleanly pulse SW_RESET -> START_CTRL, and retry
       up to 6x (covering up to ~240ms) so PHYSTATUS locks once PHYSOFTRST releases.
    2. Track pipe_clk_enabled explicitly so pipe_clk is never double-disabled
       across mux_set / switch_set / usb_exit error paths.
    3. Skip usb_power_on in switch_set when in QMPPHY_MODE_DP_ONLY.
    """
    p = KDIR / "drivers/phy/qualcomm/phy-qcom-qmp-combo.c"

    replace_once(
        p,
        '''\tstruct clk *pipe_clk;
\tstruct clk_bulk_data *clks;''',
        '''\tstruct clk *pipe_clk;
\tbool pipe_clk_enabled;
\tstruct clk_bulk_data *clks;''',
        "qmp-combo-pipe-clk-flag",
    )

    replace_once(
        p,
        '''static int qmp_combo_usb_power_on(struct phy *phy)
{
\tstruct qmp_combo *qmp = phy_get_drvdata(phy);
\tconst struct qmp_phy_cfg *cfg = qmp->cfg;
\tvoid __iomem *serdes = qmp->serdes;
\tvoid __iomem *tx = qmp->tx;
\tvoid __iomem *rx = qmp->rx;
\tvoid __iomem *tx2 = qmp->tx2;
\tvoid __iomem *rx2 = qmp->rx2;
\tvoid __iomem *pcs = qmp->pcs;
\tvoid __iomem *pcs_usb = qmp->pcs_usb;
\tvoid __iomem *status;
\tunsigned int val;
\tint ret;

\tqmp_configure(qmp->dev, serdes, cfg->serdes_tbl, cfg->serdes_tbl_num);

\tret = clk_prepare_enable(qmp->pipe_clk);
\tif (ret) {
\t\tdev_err(qmp->dev, "pipe_clk enable failed err=%d\\n", ret);
\t\treturn ret;
\t}

\t/* Tx, Rx, and PCS configurations */
\tqmp_configure_lane(qmp->dev, tx, cfg->tx_tbl, cfg->tx_tbl_num, 1);
\tqmp_configure_lane(qmp->dev, tx2, cfg->tx_tbl, cfg->tx_tbl_num, 2);

\tqmp_configure_lane(qmp->dev, rx, cfg->rx_tbl, cfg->rx_tbl_num, 1);
\tqmp_configure_lane(qmp->dev, rx2, cfg->rx_tbl, cfg->rx_tbl_num, 2);

\tqmp_configure(qmp->dev, pcs, cfg->pcs_tbl, cfg->pcs_tbl_num);
\tqmp_configure(qmp->dev, qmp->pcs_misc, cfg->pcs_misc_tbl, cfg->pcs_misc_tbl_num);


\tif (pcs_usb)
\t\tqmp_configure(qmp->dev, pcs_usb, cfg->pcs_usb_tbl,
\t\t\t      cfg->pcs_usb_tbl_num);

\tif (cfg->has_pwrdn_delay)
\t\tusleep_range(10, 20);

\t/* Pull PHY out of reset state */
\tqphy_clrbits(pcs, cfg->regs[QPHY_SW_RESET], SW_RESET);

\t/* start SerDes and Phy-Coding-Sublayer */
\tqphy_setbits(pcs, cfg->regs[QPHY_START_CTRL], SERDES_START | PCS_START);

\tstatus = pcs + cfg->regs[QPHY_PCS_STATUS];
\tret = readl_poll_timeout(status, val, !(val & PHYSTATUS), 200,
\t\t\tPHY_INIT_COMPLETE_TIMEOUT);
\tif (ret) {
\t\tdev_err(qmp->dev, "phy initialization timed-out\\n");
\t\tgoto err_disable_pipe_clk;
\t}

\treturn 0;

err_disable_pipe_clk:
\tclk_disable_unprepare(qmp->pipe_clk);

\treturn ret;
}

static int qmp_combo_usb_power_off(struct phy *phy)
{
\tstruct qmp_combo *qmp = phy_get_drvdata(phy);
\tconst struct qmp_phy_cfg *cfg = qmp->cfg;

\tclk_disable_unprepare(qmp->pipe_clk);''',
        '''static int qmp_combo_enable_pipe_clk(struct qmp_combo *qmp)
{
\tint ret;

\tif (qmp->pipe_clk_enabled)
\t\treturn 0;

\tret = clk_prepare_enable(qmp->pipe_clk);
\tif (!ret)
\t\tqmp->pipe_clk_enabled = true;

\treturn ret;
}

static void qmp_combo_disable_pipe_clk(struct qmp_combo *qmp)
{
\tif (!qmp->pipe_clk_enabled)
\t\treturn;

\tclk_disable_unprepare(qmp->pipe_clk);
\tqmp->pipe_clk_enabled = false;
}

static int qmp_combo_usb_power_on(struct phy *phy)
{
\tstruct qmp_combo *qmp = phy_get_drvdata(phy);
\tconst struct qmp_phy_cfg *cfg = qmp->cfg;
\tvoid __iomem *serdes = qmp->serdes;
\tvoid __iomem *tx = qmp->tx;
\tvoid __iomem *rx = qmp->rx;
\tvoid __iomem *tx2 = qmp->tx2;
\tvoid __iomem *rx2 = qmp->rx2;
\tvoid __iomem *pcs = qmp->pcs;
\tvoid __iomem *pcs_usb = qmp->pcs_usb;
\tvoid __iomem *status;
\tunsigned int val;
\tint ret, attempt;

\tfor (attempt = 0; attempt < 6; attempt++) {
\t\tqphy_setbits(pcs, cfg->regs[QPHY_SW_RESET], SW_RESET);
\t\tqphy_clrbits(pcs, cfg->regs[QPHY_START_CTRL], SERDES_START | PCS_START);
\t\tqphy_setbits(pcs, cfg->regs[QPHY_PCS_POWER_DOWN_CONTROL], SW_PWRDN);

\t\tqmp_configure(qmp->dev, serdes, cfg->serdes_tbl, cfg->serdes_tbl_num);

\t\tret = qmp_combo_enable_pipe_clk(qmp);
\t\tif (ret) {
\t\t\tdev_err(qmp->dev, "pipe_clk enable failed err=%d\\n", ret);
\t\t\treturn ret;
\t\t}

\t\t/* Tx, Rx, and PCS configurations */
\t\tqmp_configure_lane(qmp->dev, tx, cfg->tx_tbl, cfg->tx_tbl_num, 1);
\t\tqmp_configure_lane(qmp->dev, tx2, cfg->tx_tbl, cfg->tx_tbl_num, 2);

\t\tqmp_configure_lane(qmp->dev, rx, cfg->rx_tbl, cfg->rx_tbl_num, 1);
\t\tqmp_configure_lane(qmp->dev, rx2, cfg->rx_tbl, cfg->rx_tbl_num, 2);

\t\tqmp_configure(qmp->dev, pcs, cfg->pcs_tbl, cfg->pcs_tbl_num);
\t\tqmp_configure(qmp->dev, qmp->pcs_misc, cfg->pcs_misc_tbl, cfg->pcs_misc_tbl_num);

\t\tif (pcs_usb)
\t\t\tqmp_configure(qmp->dev, pcs_usb, cfg->pcs_usb_tbl,
\t\t\t\t      cfg->pcs_usb_tbl_num);

\t\tif (cfg->has_pwrdn_delay)
\t\t\tusleep_range(10, 20);

\t\t/* Pull PHY out of reset state */
\t\tqphy_clrbits(pcs, cfg->regs[QPHY_SW_RESET], SW_RESET);

\t\t/* start SerDes and Phy-Coding-Sublayer */
\t\tqphy_setbits(pcs, cfg->regs[QPHY_START_CTRL], SERDES_START | PCS_START);

\t\tstatus = pcs + cfg->regs[QPHY_PCS_STATUS];
\t\tret = readl_poll_timeout(status, val, !(val & PHYSTATUS), 200,
\t\t\t\t\t PHY_INIT_COMPLETE_TIMEOUT * 2);
\t\tif (!ret) {
\t\t\tif (attempt > 0)
\t\t\t\tdev_info(qmp->dev, "usb3 phy locked on retry %d\\n", attempt);
\t\t\treturn 0;
\t\t}
\t\tmsleep(20);
\t}

\tdev_err(qmp->dev, "phy initialization timed-out\\n");
\tgoto err_disable_pipe_clk;

err_disable_pipe_clk:
\tqmp_combo_disable_pipe_clk(qmp);

\treturn ret;
}

static int qmp_combo_usb_power_off(struct phy *phy)
{
\tstruct qmp_combo *qmp = phy_get_drvdata(phy);
\tconst struct qmp_phy_cfg *cfg = qmp->cfg;

\tqmp_combo_disable_pipe_clk(qmp);''',
        "qmp-combo-usb-power-on-retry-and-pipe-clk",
    )

    replace_once(
        p,
        '''\t\tqmp_combo_com_init(qmp, true);
\t\tif (qmp->usb_init_count)
\t\t\tqmp_combo_usb_power_on(qmp->usb_phy);
\t\tif (qmp->dp_init_count)
\t\t\tcfg->dp_aux_init(qmp);''',
        '''\t\tqmp_combo_com_init(qmp, true);
\t\tif (qmp->usb_init_count && qmp->qmpphy_mode != QMPPHY_MODE_DP_ONLY)
\t\t\tqmp_combo_usb_power_on(qmp->usb_phy);
\t\tif (qmp->dp_init_count)
\t\t\tcfg->dp_aux_init(qmp);''',
        "qmp-combo-switch-respect-dp-only",
    )

    replace_once(
        p,
        '''\t\tif (new_mode == QMPPHY_MODE_USB3DP || new_mode == QMPPHY_MODE_USB3_ONLY) {
\t\t\tqmp_combo_usb_power_on(qmp->usb_phy);
\t\t\tif (!qmp->usb_init_count)
\t\t\t\tqmp->usb_init_count++;
\t\t}''',
        '''\t\tif (new_mode == QMPPHY_MODE_USB3DP || new_mode == QMPPHY_MODE_USB3_ONLY) {
\t\t\tif (!qmp_combo_usb_power_on(qmp->usb_phy)) {
\t\t\t\tif (!qmp->usb_init_count)
\t\t\t\t\tqmp->usb_init_count++;
\t\t\t}
\t\t}''',
        "qmp-combo-mux-check-power-on",
    )


def patch_synaptics_panel_follower():
    """Wire synaptics_tcm as a drm_panel_follower of TD4362 so disabling DSI-1
    cleanly suspends touch & disables gpio125 IRQ before panel unprepare,
    avoiding i2c-14 timeout storms & GPI DMA ring exhaustion."""
    ph = KDIR / "drivers/input/touchscreen/synaptics_tcm/synaptics_tcm_core.h"
    pc = KDIR / "drivers/input/touchscreen/synaptics_tcm/synaptics_tcm_core.c"
    pi = KDIR / "drivers/input/touchscreen/synaptics_tcm/synaptics_tcm_i2c.c"

    replace_once(
        ph,
        '#include <linux/module.h>',
        '#include <linux/module.h>\n#include <drm/drm_panel.h>',
        "syna-tcm-h-include",
    )

    replace_once(
        ph,
        '''#ifdef CONFIG_FB
\tstruct notifier_block fb_notifier;
#endif''',
        '''#ifdef CONFIG_FB
\tstruct notifier_block fb_notifier;
#endif
\tstruct drm_panel_follower panel_follower;
\tbool panel_follower_registered;''',
        "syna-tcm-h-follower-field",
    )

    # Defer i2c probe cleanly until display_panel has registered with drm_panel
    replace_once(
        pi,
        '''static int syna_tcm_i2c_probe(struct i2c_client *i2c)
{
\tint retval;''',
        '''static int syna_tcm_i2c_probe(struct i2c_client *i2c)
{
\tint retval;

#ifdef CONFIG_OF
\tif (drm_is_panel_follower(&i2c->dev)) {
\t\tstruct device_node *panel_np =
\t\t\tof_parse_phandle(i2c->dev.of_node, "panel", 0);
\t\tstruct drm_panel *panel = of_drm_find_panel(panel_np);

\t\tof_node_put(panel_np);
\t\tif (IS_ERR(panel))
\t\t\treturn PTR_ERR(panel);
\t}
#endif''',
        "syna-tcm-i2c-defer-for-panel",
    )

    # In syna_tcm_resume, fall back to reset if chip was power-cycled with lab/ibb
    # and mark init_okay=true if reset recovers after an early probe race
    replace_once(
        pc,
        '''\tretval = tcm_hcd->sleep(tcm_hcd, false);
\tif (retval < 0) {
\t\tLOGE(tcm_hcd->pdev->dev.parent,
\t\t\t\t"Failed to exit deep sleep\\n");
\t\tgoto exit;
\t}''',
        '''\tretval = tcm_hcd->sleep(tcm_hcd, false);
\tif (retval < 0) {
\t\tLOGE(tcm_hcd->pdev->dev.parent,
\t\t\t\t"Failed to exit deep sleep, resetting\\n");
\t\tgoto do_reset;
\t}''',
        "syna-tcm-resume-reset-fallback",
    )

    replace_once(
        pc,
        '''\tif (tcm_hcd->id_info.mode != MODE_APPLICATION ||
\t\t\ttcm_hcd->app_status != APP_STATUS_OK) {
\t\tLOGN(tcm_hcd->pdev->dev.parent,
\t\t\t\t"Application firmware not running\\n");
\t\tretval = 0;
\t\tgoto exit;
\t}

mod_resume:''',
        '''\tif (tcm_hcd->id_info.mode != MODE_APPLICATION ||
\t\t\ttcm_hcd->app_status != APP_STATUS_OK) {
\t\tLOGN(tcm_hcd->pdev->dev.parent,
\t\t\t\t"Application firmware not running\\n");
\t\tretval = 0;
\t\tgoto exit;
\t}
\ttcm_hcd->init_okay = true;

mod_resume:''',
        "syna-tcm-resume-mark-init-okay",
    )

    # Add drm_panel_follower callbacks right after syna_tcm_suspend
    replace_once(
        pc,
        '''\ttcm_hcd->in_suspend = true;

\treturn retval;
}

#define PINCTRL_STATE_ACTIVE''',
        '''\ttcm_hcd->in_suspend = true;

\treturn retval;
}

static int syna_tcm_panel_prepared(struct drm_panel_follower *follower)
{
\tstruct syna_tcm_hcd *tcm_hcd =
\t\tcontainer_of(follower, struct syna_tcm_hcd, panel_follower);

\tif ((!tcm_hcd->in_suspend && tcm_hcd->init_okay) || !tcm_hcd->resume_workqueue)
\t\treturn 0;

\ttcm_hcd->in_suspend = true;
\tqueue_work(tcm_hcd->resume_workqueue, &tcm_hcd->resume_work);
\treturn 0;
}

static int syna_tcm_panel_unpreparing(struct drm_panel_follower *follower)
{
\tstruct syna_tcm_hcd *tcm_hcd =
\t\tcontainer_of(follower, struct syna_tcm_hcd, panel_follower);

\tif (!tcm_hcd->init_okay)
\t\treturn 0;

\tcancel_work_sync(&tcm_hcd->resume_work);
\treturn syna_tcm_suspend(&tcm_hcd->pdev->dev);
}

static const struct drm_panel_follower_funcs syna_tcm_panel_follower_funcs = {
\t.panel_prepared = syna_tcm_panel_prepared,
\t.panel_unpreparing = syna_tcm_panel_unpreparing,
};

#define PINCTRL_STATE_ACTIVE''',
        "syna-tcm-panel-follower-cbs",
    )

    # Register follower at end of syna_tcm_probe
    replace_once(
        pc,
        '''\tmod_pool.tcm_hcd = tcm_hcd;
\tmod_pool.queue_work = true;
\tqueue_work(mod_pool.workqueue, &mod_pool.work);

\treturn 0;''',
        '''\tmod_pool.tcm_hcd = tcm_hcd;
\tmod_pool.queue_work = true;
\tqueue_work(mod_pool.workqueue, &mod_pool.work);

\tif (drm_is_panel_follower(tcm_hcd->pdev->dev.parent)) {
\t\ttcm_hcd->panel_follower.funcs = &syna_tcm_panel_follower_funcs;
\t\tretval = drm_panel_add_follower(tcm_hcd->pdev->dev.parent,
\t\t\t\t\t\t&tcm_hcd->panel_follower);
\t\tif (retval < 0)
\t\t\tLOGE(tcm_hcd->pdev->dev.parent,
\t\t\t     "Failed to register drm panel follower: %d\\n", retval);
\t\telse
\t\t\ttcm_hcd->panel_follower_registered = true;
\t}

\treturn 0;''',
        "syna-tcm-panel-follower-register",
    )

    # Unregister follower in syna_tcm_remove
    replace_once(
        pc,
        '''\tstruct syna_tcm_hcd *tcm_hcd = platform_get_drvdata(pdev);
\tconst struct syna_tcm_board_data *bdata = tcm_hcd->hw_if->bdata;

\tmutex_lock(&mod_pool.mutex);''',
        '''\tstruct syna_tcm_hcd *tcm_hcd = platform_get_drvdata(pdev);
\tconst struct syna_tcm_board_data *bdata = tcm_hcd->hw_if->bdata;

\tif (tcm_hcd->panel_follower_registered)
\t\tdrm_panel_remove_follower(&tcm_hcd->panel_follower);

\tmutex_lock(&mod_pool.mutex);''',
        "syna-tcm-panel-follower-remove",
    )


def patch_sdm845_audio_dp():
    p = KDIR / "sound/soc/qcom/sdm845.c"
    replace_once(
        p,
        '''\tcase QUATERNARY_MI2S_RX:
\tcase SECONDARY_MI2S_RX:
\t\tbreak;''',
        '''\tcase QUATERNARY_MI2S_RX:
\tcase SECONDARY_MI2S_RX:
\tcase DISPLAY_PORT_RX:
\t\tbreak;''',
        "sdm845-hw-params-dp",
    )
    replace_once(
        p,
        '''\tcase QUATERNARY_MI2S_RX:
\t\tcodec_dai_fmt |= SND_SOC_DAIFMT_NB_NF | SND_SOC_DAIFMT_I2S;''',
        '''\tcase DISPLAY_PORT_RX:
\t\tbreak;
\tcase QUATERNARY_MI2S_RX:
\t\tcodec_dai_fmt |= SND_SOC_DAIFMT_NB_NF | SND_SOC_DAIFMT_I2S;''',
        "sdm845-startup-dp",
    )
    replace_once(
        p,
        '''\tcase SLIMBUS_0_RX...SLIMBUS_6_TX:
\tcase QUATERNARY_MI2S_RX:
\t\tbreak;''',
        '''\tcase SLIMBUS_0_RX...SLIMBUS_6_TX:
\tcase QUATERNARY_MI2S_RX:
\tcase DISPLAY_PORT_RX:
\t\tbreak;''',
        "sdm845-shutdown-dp",
    )


def patch_dts():
    dts = KDIR / "arch/arm64/boot/dts/qcom/sdm845-smartisan-trident.dts"
    txt = dts.read_text(encoding="utf-8")

    # Add USB PD header for PDO_FIXED macros
    if "dt-bindings/usb/pd.h" not in txt:
        replace_once(
            dts,
            "#include <dt-bindings/sound/qcom,q6voice.h>",
            "#include <dt-bindings/sound/qcom,q6voice.h>\n#include <dt-bindings/usb/pd.h>",
            "dts-pd-header",
        )

    # 0. Keep Intelligo@5d on i2c-12 powered/un-clamped (factory dtbo fragment@60/61):
    #    gpio69 (ig_iovadd_enable) HIGH + vreg_l21a_2p95 always-on + gpio8 (ig reset) HIGH
    replace_once(
        dts,
        '''\tvph_pwr: vph-pwr-regulator {
\t\tcompatible = "regulator-fixed";
\t\tregulator-name = "vph_pwr";
\t\tregulator-min-microvolt = <3700000>;
\t\tregulator-max-microvolt = <3700000>;
\t};''',
        '''\tvph_pwr: vph-pwr-regulator {
\t\tcompatible = "regulator-fixed";
\t\tregulator-name = "vph_pwr";
\t\tregulator-min-microvolt = <3700000>;
\t\tregulator-max-microvolt = <3700000>;
\t};

\tig_iovadd_supply: ig-iovadd-regulator {
\t\tcompatible = "regulator-fixed";
\t\tregulator-name = "ig_iovadd_supply";
\t\tregulator-min-microvolt = <1800000>;
\t\tregulator-max-microvolt = <1800000>;
\t\tgpio = <&tlmm 69 GPIO_ACTIVE_HIGH>;
\t\tenable-active-high;
\t\tregulator-always-on;
\t\tregulator-boot-on;
\t};''',
        "dts-ig-iovadd-reg",
    )

    replace_once(
        dts,
        '''\t\tvreg_l21a_2p95: ldo21 {
\t\t\tregulator-min-microvolt = <2704000>;
\t\t\tregulator-max-microvolt = <2960000>;
\t\t\tregulator-initial-mode = <RPMH_REGULATOR_MODE_HPM>;
\t\t};''',
        '''\t\tvreg_l21a_2p95: ldo21 {
\t\t\tregulator-min-microvolt = <2704000>;
\t\t\tregulator-max-microvolt = <2960000>;
\t\t\tregulator-initial-mode = <RPMH_REGULATOR_MODE_HPM>;
\t\t\tregulator-always-on;
\t\t\tregulator-boot-on;
\t\t};''',
        "dts-l21a-always-on",
    )

    # Delete dmas/dma-names on i2c3 and i2c12 so they run in FIFO mode.
    # NOTE: i2c14 (a98000.i2c: touch + TUSB544) has FIFO_IF_DISABLE=1 in hardware
    # and REQUIRES gpi_dma1 to probe!
    replace_once(
        dts,
        '''&i2c3 {
\tclock-frequency = <400000>;

\tstatus = "okay";''',
        '''&i2c3 {
\tclock-frequency = <400000>;
\t/delete-property/ dmas;
\t/delete-property/ dma-names;

\tstatus = "okay";''',
        "dts-i2c3-fifo",
    )

    replace_once(
        dts,
        '''&i2c12 {
    status = "okay";
    clock-frequency = <100000>;''',
        '''&i2c12 {
    status = "okay";
    clock-frequency = <100000>;
    /delete-property/ dmas;
    /delete-property/ dma-names;''',
        "dts-i2c12-fifo",
    )

    replace_once(
        dts,
        '''&qup_i2c12_default {
\tdrive-strength = <2>;
\tbias-disable;
};''',
        '''&qup_i2c12_default {
\tdrive-strength = <2>;
\tbias-pull-up;
};''',
        "dts-i2c12-pullup",
    )

    replace_once(
        dts,
        '''&tlmm {
\tgpio-reserved-ranges = <0 4>, <81 4>;''',
        '''&tlmm {
\tgpio-reserved-ranges = <0 4>, <81 4>;

\tig_reset_hog: ig-reset-hog {
\t\tgpio-hog;
\t\tgpios = <8 GPIO_ACTIVE_HIGH>;
\t\toutput-high;
\t\tline-name = "ig-reset-n";
\t};''',
        "dts-ig-reset-hog",
    )

    # 1. Add sound-name-prefix to Left/Right MAX98927 amps
    replace_once(
        dts,
        '''    spkamp_left: max98927@39 {
        compatible = "maxim,max98927";
        reg = <0x39>;
        #sound-dai-cells = <0>;''',
        '''    spkamp_left: max98927@39 {
        compatible = "maxim,max98927";
        reg = <0x39>;
        #sound-dai-cells = <0>;
        sound-name-prefix = "Left";''',
        "dts-max98927-left",
    )
    replace_once(
        dts,
        '''    spkamp_right: max98927@3a {
        compatible = "maxim,max98927";
        reg = <0x3a>;
        #sound-dai-cells = <0>;''',
        '''    spkamp_right: max98927@3a {
        compatible = "maxim,max98927";
        reg = <0x3a>;
        #sound-dai-cells = <0>;
        sound-name-prefix = "Right";''',
        "dts-max98927-right",
    )

    # 2. Add TUSB544 redriver/mux @ 0x10 on i2c14 (uses gpi_dma1 because FIFO_IF_DISABLE=1 on a98000.i2c)
    #    Keep vreg_l14a_1p88 always-on (shared by panel@0 & tusb544@10) and link touchscreen@4b to display_panel
    replace_once(
        dts,
        '''\t\tvreg_l14a_1p88: ldo14 {
\t\t\tregulator-min-microvolt = <1800000>;
\t\t\tregulator-max-microvolt = <1800000>;
\t\t\tregulator-initial-mode = <RPMH_REGULATOR_MODE_HPM>;
\t\t\tregulator-boot-on;
\t\t};''',
        '''\t\tvreg_l14a_1p88: ldo14 {
\t\t\tregulator-min-microvolt = <1800000>;
\t\t\tregulator-max-microvolt = <1800000>;
\t\t\tregulator-initial-mode = <RPMH_REGULATOR_MODE_HPM>;
\t\t\tregulator-always-on;
\t\t\tregulator-boot-on;
\t\t};''',
        "dts-l14a-always-on",
    )

    replace_once(
        dts,
        '''&i2c14 {
    status = "okay";
    clock-frequency = <400000>;

    touchscreen@4b {
        compatible = "synaptics,tcm-i2c";
        reg = <0x4b>;''',
        '''&i2c14 {
    status = "okay";
    clock-frequency = <400000>;

    tusb544: typec-mux@10 {
        compatible = "ti,tusb544";
        reg = <0x10>;
        orientation-switch;
        mode-switch;
        vddio-supply = <&vreg_l14a_1p88>;
        dvdd-en-gpios = <&tlmm 36 GPIO_ACTIVE_HIGH>;
        dp-sw-gpios = <&tlmm 88 GPIO_ACTIVE_HIGH>;
        uart-sel-gpios = <&tlmm 103 GPIO_ACTIVE_HIGH>;
        mic-sel-gpios = <&pm8998_gpios 17 GPIO_ACTIVE_HIGH>;
        usbc-asel-gpios = <&pmi8998_gpios 10 GPIO_ACTIVE_HIGH>;
        aux-sel-gpios = <&tlmm 51 GPIO_ACTIVE_HIGH>;
        ti-aux-sel-gpios = <&tlmm 86 GPIO_ACTIVE_HIGH>;
        ti-aux-oe-gpios = <&tlmm 87 GPIO_ACTIVE_HIGH>;

        port {
            tusb544_in: endpoint {
                remote-endpoint = <&pmi8998_typec_sbu_out>;
            };
        };
    };

    touchscreen@4b {
        compatible = "synaptics,tcm-i2c";
        reg = <0x4b>;''',
        "dts-tusb544",
    )

    # Fix simple-framebuffer ioremap-on-RAM WARN by marking cont_splash_mem no-map
    replace_once(
        dts,
        '''\t\tcont_splash_mem: splash@9d400000 {
\t\t\treg = <0x00 0x9d400000 0x00 0x2400000>;
\t\t\tlabel = "cont_splash_region";
\t\t\tphandle = <0x4d0>;
\t\t};''',
        '''\t\tcont_splash_mem: splash@9d400000 {
\t\t\treg = <0x00 0x9d400000 0x00 0x2400000>;
\t\t\tno-map;
\t\t\tlabel = "cont_splash_region";
\t\t\tphandle = <0x4d0>;
\t\t};''',
        "dts-cont-splash-no-map",
    )

    # Fix pmi8998_wled string indices to match factory dtbo led-strings-list = [01 02 03]
    # (0-based sink indices 1, 2, 3 -> WLED4_SINK_REG_CURR_SINK = 0xe0, matching ABL;
    # String 0 is physically unconnected on Smartisan R1, so <0 1 2> drove an open string
    # and triggered 31,730 wled_ovp_irq/sec = 68% CPU0 load & 61C heat!) and drop dup num-strings.
    replace_once(
        dts,
        '''    qcom,enabled-strings = <0 1 2>;        /* 对应 led-strings-list = [01 02 03] */
    qcom,num-strings = <3>;                /* 使用3串 */''',
        '''    qcom,enabled-strings = <1 2 3>;        /* 原厂 dtbo led-strings-list = [01 02 03] (0-based, String 0 未接) */''',
        "dts-wled-fix-strings-123",
    )

    # Remove allow-set-time on pm8998_rtc (TZ write-protects SPMI 0x6046, causing ~5,000 log lines/hr)
    replace_once(
        dts,
        '''&pm8998_rtc {
\tallow-set-time;
};

''',
        "",
        "dts-rtc-no-allow-set-time",
    )

    # Remove bogus qcom,snps-dwc3 compatible on legacy split &usb_1 node
    replace_once(
        dts,
        '''&usb_1 {
\tcompatible = "qcom,sdm845-dwc3", "qcom,snps-dwc3", "qcom,dwc3";
\tstatus = "okay";
};''',
        '''&usb_1 {
\tstatus = "okay";
};''',
        "dts-usb1-clean-compat",
    )

    # 3. Fix QUATERNARY_MI2S RX/TX sd-lines (factory dtbo: rx-lines=0x1 -> line 0, tx-lines=0x2 -> line 1)
    replace_once(
        dts,
        '''&q6afedai {
\tdai@22 {
\t\treg = <QUATERNARY_MI2S_RX>;
\t\tqcom,sd-lines = <1>;
\t};

\tdai@23 {
\t\treg = <QUATERNARY_MI2S_TX>;
\t\tqcom,sd-lines = <0>;
\t};
};''',
        '''&q6afedai {
\tdai@22 {
\t\treg = <QUATERNARY_MI2S_RX>;
\t\tqcom,sd-lines = <0>;
\t};

\tdai@23 {
\t\treg = <QUATERNARY_MI2S_TX>;
\t\tqcom,sd-lines = <1>;
\t};
};''',
        "dts-mi2s-sd-lines",
    )

    # 4. Disable gpi_dma0 (i2c3 uses FIFO mode), keep gpi_dma1 ENABLED (i2c14 has FIFO_IF_DISABLE=1!)
    replace_once(
        dts,
        '''&gpi_dma0 {
\tstatus = "okay";
};

&gpi_dma1 {
\tstatus = "okay";
};''',
        '''&gpi_dma0 {
\tstatus = "disabled";
};

&gpi_dma1 {
\tstatus = "okay";
};''',
        "dts-disable-gpi-dma0-keep-dma1",
    )

    # 5. Enable both stereo MAX98927 amps in speaker-dai-link
    replace_once(
        dts,
        '''\t\tcodec {
//            sound-dai = <&spkamp_left>;
\t\t\tsound-dai = <&spkamp_right>;
\t\t};''',
        '''\t\tcodec {
\t\t\tsound-dai = <&spkamp_left>, <&spkamp_right>;
\t\t};''',
        "dts-stereo-speakers",
    )

    # 6. Wire DisplayPort audio DAI link + remove bogus alert-slider + add real Idea Pills key (gpio37) + drop bogus ts_1p8_supply
    replace_once(
        dts,
        '''\t/*
\t * The touchscreen regulator seems to be controlled somehow by a gpio.
\t * Model it as a fixed regulator and keep it on. Without schematics we
\t * don't know how this is actually wired up...
\t */
\tts_1p8_supply: ts-1p8-regulator {
\t\tcompatible = "regulator-fixed";
\t\tregulator-name = "ts_1p8_supply";

\t\tregulator-min-microvolt = <1800000>;
\t\tregulator-max-microvolt = <1800000>;

\t\tgpio = <&tlmm 88 0>;
\t\tenable-active-high;
\t};

''',
        "",
        "dts-drop-bogus-ts-1p8-gpio88",
    )

    replace_once(
        dts,
        '''\talert-slider {
\t\tcompatible = "gpio-keys";
\t\tlabel = "Alert slider";

\t\tpinctrl-0 = <&alert_slider_default>;
\t\tpinctrl-names = "default";

\t\tswitch-top {
\t\t\tlabel = "Silent";
\t\t\tlinux,input-type = <EV_ABS>;
\t\t\tlinux,code = <ABS_SND_PROFILE>;
\t\t\tlinux,input-value = <SND_PROFILE_SILENT>;
\t\t\tgpios = <&tlmm 126 GPIO_ACTIVE_LOW>;
\t\t\tlinux,can-disable;
\t\t};

\t\tswitch-middle {
\t\t\tlabel = "Vibrate";
\t\t\tlinux,input-type = <EV_ABS>;
\t\t\tlinux,code = <ABS_SND_PROFILE>;
\t\t\tlinux,input-value = <SND_PROFILE_VIBRATE>;
\t\t\tgpios = <&tlmm 52 GPIO_ACTIVE_LOW>;
\t\t\tlinux,can-disable;
\t\t};

\t\tswitch-bottom {
\t\t\tlabel = "Ring";
\t\t\tlinux,input-type = <EV_ABS>;
\t\t\tlinux,code = <ABS_SND_PROFILE>;
\t\t\tlinux,input-value = <SND_PROFILE_RING>;
\t\t\tgpios = <&tlmm 24 GPIO_ACTIVE_LOW>;
\t\t\tlinux,can-disable;
\t\t};
\t};

''',
        "",
        "dts-drop-bogus-alert-slider",
    )

    replace_once(
        dts,
        '''\t/* ====== 警告滑块 ====== */
\talert_slider_default: alert-slider-default-state {
\t\tpins = "gpio126", "gpio52", "gpio24";
\t\tfunction = "gpio";
\t\tdrive-strength = <2>;
\t\tbias-disable;
\t};''',
        '''\t/* ====== 闪念胶囊键 (原厂 dtbo fragment@29/73: gpio37) ====== */
\tshortcuts_gpio_default: shortcuts-gpio-default-state {
\t\tpins = "gpio37";
\t\tfunction = "gpio";
\t\tdrive-strength = <2>;
\t\tbias-pull-up;
\t};''',
        "dts-shortcuts-pinctrl",
    )

    replace_once(
        dts,
        '''\tgpio-keys {
\t\tcompatible = "gpio-keys";
\t\tlabel = "Volume keys";
\t\tautorepeat;

\t\tpinctrl-names = "default";
\t\tpinctrl-0 = <&volume_down_gpio>;

\t\tkey-vol-down {
\t\t\tlabel = "Volume down";
\t\t\tlinux,code = <KEY_VOLUMEDOWN>;
\t\t\tgpios = <&pm8998_gpios 6 GPIO_ACTIVE_LOW>;
\t\t\tdebounce-interval = <15>;
\t\t};
\t};''',
        '''\tgpio-keys {
\t\tcompatible = "gpio-keys";
\t\tlabel = "Volume keys";
\t\tautorepeat;

\t\tpinctrl-names = "default";
\t\tpinctrl-0 = <&volume_down_gpio &shortcuts_gpio_default>;

\t\tkey-vol-down {
\t\t\tlabel = "Volume down";
\t\t\tlinux,code = <KEY_VOLUMEDOWN>;
\t\t\tgpios = <&pm8998_gpios 6 GPIO_ACTIVE_LOW>;
\t\t\tdebounce-interval = <15>;
\t\t};

\t\tkey-shortcuts {
\t\t\tlabel = "Idea Pills";
\t\t\tlinux,code = <KEY_CAMERA>;
\t\t\tgpios = <&tlmm 37 GPIO_ACTIVE_LOW>;
\t\t\tdebounce-interval = <15>;
\t\t};
\t};''',
        "dts-idea-pills-key",
    )

    replace_once(
        dts,
        '''\tslimcap3-dai-link {
\t\tlink-name = "SLIM Capture 3";
\t\tcpu {
\t\t\tsound-dai = <&q6afedai SLIMBUS_2_TX>;
\t\t};
\t\tplatform {
\t\t\tsound-dai = <&q6routing>;
\t\t};
\t\tcodec {
\t\t\tsound-dai = <&wcd9340 5>;
\t\t};
\t};
};''',
        '''\tslimcap3-dai-link {
\t\tlink-name = "SLIM Capture 3";
\t\tcpu {
\t\t\tsound-dai = <&q6afedai SLIMBUS_2_TX>;
\t\t};
\t\tplatform {
\t\t\tsound-dai = <&q6routing>;
\t\t};
\t\tcodec {
\t\t\tsound-dai = <&wcd9340 5>;
\t\t};
\t};

\tdp-dai-link {
\t\tlink-name = "DisplayPort Playback";
\t\tcpu {
\t\t\tsound-dai = <&q6afedai DISPLAY_PORT_RX>;
\t\t};
\t\tplatform {
\t\t\tsound-dai = <&q6routing>;
\t\t};
\t\tcodec {
\t\t\tsound-dai = <&mdss_dp>;
\t\t};
\t};
};''',
        "dts-dp-audio-dai-link",
    )

    # 7. Wire PMI8998 Type-C + PDPHY (0x1300 + 0x1700), usb_1_qmpphy, and mdss_dp (4K60)
    replace_once(
        dts,
        '''&pmi8998_typec {
\tstatus = "okay";

\tconnector {
\t\tcompatible = "usb-c-connector";
\t\tlabel = "USB-C";
\t\tpower-role = "dual";
\t\tdata-role = "dual";
\t\ttry-power-role = "sink";

\t\tports {
\t\t\t#address-cells = <1>;
\t\t\t#size-cells = <0>;

\t\t\tport@0 {
\t\t\t\treg = <0>;
\t\t\t\tpmi8998_hs_in: endpoint {
\t\t\t\t\tremote-endpoint = <&usb_1_dwc3_hs>;
\t\t\t\t};
\t\t\t};
\t\t};
\t};
};''',
        '''&mdss_dp {
\t#sound-dai-cells = <0>;
\tstatus = "okay";
};

&mdss_dp_out {
\tdata-lanes = <0 1 2 3>;
};

&pmi8998_typec {
\tcompatible = "qcom,pmi8998-tcpm-typec";
\treg = <0x1300>, <0x1700>;
\tinterrupts = <0x2 0x13 0x7 IRQ_TYPE_EDGE_BOTH>,
\t\t     <0x2 0x17 0x0 IRQ_TYPE_EDGE_RISING>,
\t\t     <0x2 0x17 0x1 IRQ_TYPE_EDGE_RISING>,
\t\t     <0x2 0x17 0x2 IRQ_TYPE_EDGE_RISING>,
\t\t     <0x2 0x17 0x3 IRQ_TYPE_EDGE_RISING>,
\t\t     <0x2 0x17 0x4 IRQ_TYPE_EDGE_RISING>,
\t\t     <0x2 0x17 0x5 IRQ_TYPE_EDGE_RISING>,
\t\t     <0x2 0x17 0x6 IRQ_TYPE_EDGE_RISING>;
\tinterrupt-names = "type-c-change",
\t\t\t  "sig-tx",
\t\t\t  "sig-rx",
\t\t\t  "msg-tx",
\t\t\t  "msg-rx",
\t\t\t  "msg-tx-failed",
\t\t\t  "msg-tx-discarded",
\t\t\t  "msg-rx-discarded";
\tvdd-pdphy-supply = <&vreg_l24a_3p075>;
\tvdd-vbus-supply = <&pmi8998_vbus>;
\tstatus = "okay";

\tconnector {
\t\tcompatible = "usb-c-connector";
\t\tlabel = "USB-C";
\t\tpower-role = "dual";
\t\tdata-role = "dual";
\t\ttry-power-role = "sink";
\t\tself-powered;
\t\top-sink-microwatt = <15000000>;
\t\tsource-pdos = <PDO_FIXED(5000, 1500,
\t\t\t\t\t PDO_FIXED_DUAL_ROLE |
\t\t\t\t\t PDO_FIXED_USB_COMM |
\t\t\t\t\t PDO_FIXED_DATA_SWAP)>;
\t\tsink-pdos = <PDO_FIXED(5000, 3000,
\t\t\t\t       PDO_FIXED_DUAL_ROLE |
\t\t\t\t       PDO_FIXED_USB_COMM |
\t\t\t\t       PDO_FIXED_DATA_SWAP)
\t\t\t     PDO_FIXED(9000, 2000,
\t\t\t\t       PDO_FIXED_DUAL_ROLE |
\t\t\t\t       PDO_FIXED_USB_COMM |
\t\t\t\t       PDO_FIXED_DATA_SWAP)>;

\t\taltmodes {
\t\t\tdisplayport {
\t\t\t\tsvid = /bits/ 16 <0xff01>;
\t\t\t\tvdo = <0x00001c46>;
\t\t\t};
\t\t};

\t\tports {
\t\t\t#address-cells = <1>;
\t\t\t#size-cells = <0>;

\t\t\tport@0 {
\t\t\t\treg = <0>;
\t\t\t\tpmi8998_hs_in: endpoint {
\t\t\t\t\tremote-endpoint = <&usb_1_dwc3_hs>;
\t\t\t\t};
\t\t\t};

\t\t\tport@1 {
\t\t\t\treg = <1>;
\t\t\t\tpmi8998_typec_mux_in: endpoint {
\t\t\t\t\tremote-endpoint = <&usb_1_qmpphy_out>;
\t\t\t\t};
\t\t\t};

\t\t\tport@2 {
\t\t\t\treg = <2>;
\t\t\t\tpmi8998_typec_sbu_out: endpoint {
\t\t\t\t\tremote-endpoint = <&tusb544_in>;
\t\t\t\t};
\t\t\t};
\t\t};
\t};
};''',
        "dts-dp-and-tcpm",
    )

    replace_once(
        dts,
        '''&usb_1_qmpphy {
    vdda-phy-supply = <&vdda_usb1_ss_core>;   // 880mV
    vdda-pll-supply = <&vreg_l26a_1p2>;       // 1.2V
    
    status = "okay";
};''',
        '''&usb_1_qmpphy {
    vdda-phy-supply = <&vreg_l26a_1p2>;       // 1.2V (matches mainline SDM845)
    vdda-pll-supply = <&vreg_l1a_0p875>;      // 880mV (matches mainline SDM845)
    orientation-switch;
    mode-switch;
    status = "okay";
};

&usb_1_qmpphy_out {
    remote-endpoint = <&pmi8998_typec_mux_in>;
};''',
        "dts-qmpphy-switch-mux",
    )


def patch_dp_audio_fixes():
    # 1. drm_hdmi_audio_helper.c (upstream fix 0101):
    #    hdmi-codec runs .hw_params BEFORE q6afe_dai_prepare(). Without .hw_params,
    #    msm_dp_audio_prepare() never configures the DP audio engine before AFE port
    #    0x6020 DEVICE_START, causing ADSP to time out (-110) and reject retries (0x9).
    p_helper = KDIR / "drivers/gpu/drm/display/drm_hdmi_audio_helper.c"
    replace_once(
        p_helper,
        '''static const struct hdmi_codec_ops drm_connector_hdmi_audio_ops = {
\t.audio_startup = drm_connector_hdmi_audio_startup,
\t.prepare = drm_connector_hdmi_audio_prepare,''',
        '''static const struct hdmi_codec_ops drm_connector_hdmi_audio_ops = {
\t.audio_startup = drm_connector_hdmi_audio_startup,
\t.hw_params = drm_connector_hdmi_audio_prepare,
\t.prepare = drm_connector_hdmi_audio_prepare,''',
        "dp-audio-helper-hw-params",
    )

    # 2. dp_audio.c:
    #    Return -ENODEV immediately when DP link is off so unplugged boot does not
    #    stall 15s waiting for ADSP 0x6020 timeouts. r1-desktop-helper restarts
    #    wireplumber once on TV hotplug if HDMI profile was dropped.
    p_dp = KDIR / "drivers/gpu/drm/msm/dp/dp_audio.c"
    replace_once(
        p_dp,
        '''\tif (!msm_dp_display->power_on) {
\t\trc = -EINVAL;
\t\tgoto end;
\t}''',
        '''\tif (!msm_dp_display->power_on) {
\t\trc = -ENODEV;
\t\tgoto end;
\t}''',
        "dp-audio-unplugged-enodev",
    )
    replace_once(
        p_dp,
        '''\tmsm_dp_audio_enable(audio, true);
\tmsm_dp_display_signal_audio_start(msm_dp_display);
\tmsm_dp_display->audio_enabled = true;''',
        '''\tmsm_dp_audio_enable(audio, true);
\tmsm_dp_display_signal_audio_start(msm_dp_display);
\tmsm_dp_display->audio_enabled = true;
\tdev_info(&audio->pdev->dev,
\t\t "dp_audio_prepare: power_on=%d ch=%u bw=0x%x lanes=%u\\n",
\t\t msm_dp_display->power_on, audio->channels,
\t\t audio->msm_dp_audio.bw_code, audio->msm_dp_audio.lane_count);''',
        "dp-audio-prepare-log",
    )

    # 3. q6afe-dai.c (patch 0102):
    #    Clear is_port_started after stop in prepare, and stop DISPLAY_PORT_RX in hw_free
    #    BEFORE msm_dp_audio_shutdown() disables the DP audio clock.
    p_dai = KDIR / "sound/soc/qcom/qdsp6/q6afe-dai.c"
    replace_once(
        p_dai,
        '''\t\tif (rc < 0) {
\t\t\tdev_err(dai->dev, "fail to close AFE port (%d)\\n", rc);
\t\t\treturn rc;
\t\t}
\t}

\tswitch (dai->id) {''',
        '''\t\tif (rc < 0) {
\t\t\tdev_err(dai->dev, "fail to close AFE port (%d)\\n", rc);
\t\t\treturn rc;
\t\t}
\t\tdai_data->is_port_started[dai->id] = false;
\t}

\tswitch (dai->id) {''',
        "q6afe-dai-clear-started",
    )
    replace_once(
        p_dai,
        '''\tdai_data->is_port_started[dai->id] = true;

\treturn 0;
}

static int q6slim_set_channel_map(''',
        '''\tdai_data->is_port_started[dai->id] = true;

\treturn 0;
}

static int q6hdmi_dai_hw_free(struct snd_pcm_substream *substream,
\t\t\t      struct snd_soc_dai *dai)
{
\tstruct q6afe_dai_data *dai_data = dev_get_drvdata(dai->dev);
\tint ret;

\tif (dai->id != DISPLAY_PORT_RX || !dai_data->is_port_started[dai->id])
\t\treturn 0;

\t/* Stop AFE before the DP codec shutdown disables its audio clock. */
\tret = q6afe_port_stop(dai_data->port[dai->id]);
\tif (ret < 0)
\t\treturn ret;

\tdai_data->is_port_started[dai->id] = false;

\treturn 0;
}

static int q6slim_set_channel_map(''',
        "q6afe-dai-dp-hw-free",
    )
    replace_once(
        p_dai,
        '''static const struct snd_soc_dai_ops q6hdmi_ops = {
\t.probe\t\t\t= msm_dai_q6_dai_probe,
\t.remove\t\t\t= msm_dai_q6_dai_remove,
\t.prepare\t\t= q6afe_dai_prepare,
\t.hw_params\t\t= q6hdmi_hw_params,
\t.shutdown\t\t= q6afe_dai_shutdown,
};''',
        '''static const struct snd_soc_dai_ops q6hdmi_ops = {
\t.probe\t\t\t= msm_dai_q6_dai_probe,
\t.remove\t\t\t= msm_dai_q6_dai_remove,
\t.prepare\t\t= q6afe_dai_prepare,
\t.hw_params\t\t= q6hdmi_hw_params,
\t.hw_free\t\t= q6hdmi_dai_hw_free,
\t.shutdown\t\t= q6afe_dai_shutdown,
};''',
        "q6afe-dai-dp-ops",
    )

    # 4. q6asm-dai.c (patch 0103):
    #    Reset queue_ptr on STOP so reusing the PCM handle never stalls.
    p_asm = KDIR / "sound/soc/qcom/qdsp6/q6asm-dai.c"
    replace_once(
        p_asm,
        '''\tcase SNDRV_PCM_TRIGGER_STOP:
\t\t// prtd->state = Q6ASM_STREAM_STOPPED;
\t\tret = q6asm_cmd_nowait(prtd->audio_client, prtd->stream_id,
\t\t\t\t       CMD_EOS);
\t\tbreak;''',
        '''\tcase SNDRV_PCM_TRIGGER_STOP:
\t\t// prtd->state = Q6ASM_STREAM_STOPPED;
\t\tret = q6asm_cmd_nowait(prtd->audio_client, prtd->stream_id,
\t\t\t\t       CMD_EOS);
\t\tprtd->queue_ptr = 0;
\t\tbreak;''',
        "q6asm-dai-reset-queue-ptr",
    )

    # 5. q6afe.c: log DP port cfg + distinguish set_param_v2 vs DEVICE_START failures
    p_afe = KDIR / "sound/soc/qcom/qdsp6/q6afe.c"
    replace_once(
        p_afe,
        '''\tret  = q6afe_port_set_param_v2(port, &port->port_cfg, param_id,
\t\t\t\t       AFE_MODULE_AUDIO_DEV_INTERFACE,
\t\t\t\t       sizeof(port->port_cfg));
\tif (ret) {
\t\tdev_err(afe->dev, "AFE enable for port 0x%x failed %d\\n",
\t\t\tport_id, ret);
\t\treturn ret;
\t}''',
        '''\tif (port_id == AFE_PORT_ID_HDMI_OVER_DP_RX)
\t\tdev_info(afe->dev,
\t\t\t "AFE DP start: port=0x%x param=0x%x ver=%u dt=%u ca=%u sr=%u bw=%u sz=%zu\\n",
\t\t\t port_id, param_id,
\t\t\t port->port_cfg.hdmi_multi_ch.hdmi_cfg_minor_version,
\t\t\t port->port_cfg.hdmi_multi_ch.datatype,
\t\t\t port->port_cfg.hdmi_multi_ch.channel_allocation,
\t\t\t port->port_cfg.hdmi_multi_ch.sample_rate,
\t\t\t port->port_cfg.hdmi_multi_ch.bit_width,
\t\t\t sizeof(port->port_cfg));

\tret  = q6afe_port_set_param_v2(port, &port->port_cfg, param_id,
\t\t\t\t       AFE_MODULE_AUDIO_DEV_INTERFACE,
\t\t\t\t       sizeof(port->port_cfg));
\tif (ret) {
\t\tdev_err(afe->dev, "AFE set_param_v2 for port 0x%x failed %d\\n",
\t\t\tport_id, ret);
\t\treturn ret;
\t}''',
        "q6afe-dp-start-log",
    )


def patch_dpu_sdm845_ctl_flush():
    """Fix SDM845 (DPU 4.0) DP video-mode vblank timeout: 80 (stale CTL_FLUSH bit).

    1. On DPU < 5 (legacy non-Active CTL where reset_intf_cfg == NULL),
       dpu_encoder_phys_vid_disable() stops INTF timing BEFORE calling
       dpu_encoder_helper_phys_cleanup(). Calling trigger_flush() afterwards
       writes old LM/SSPP bits (e.g. LM_1 = 0x80 from fbcon->kwin modeset) into
       CTL_FLUSH while INTF is stopped; CTL_SW_RESET does not clear CTL_FLUSH on
       SDM845, so when CTL_3 is reused with LM_2+LM_5, bit 0x80 stays set forever
       and stalls every single TV frame for 50ms (~13 FPS + taskbar flicker).
       Fix: clear stale pending_flush first, and skip post-disable video-mode
       trigger_flush/trigger_start on legacy non-Active CTL.
    2. In dpu_encoder_phys_vid_wait_for_commit_done(), check only the current
       commit's pending_flush bits (matching dpu_encoder_phys_vid_vblank_irq)
       rather than requiring all 32 bits of CTL_FLUSH == 0.
    """
    p_enc = KDIR / "drivers/gpu/drm/msm/disp/dpu1/dpu_encoder.c"
    replace_once(
        p_enc,
        '''\tctl->ops.reset(ctl);

\tdpu_encoder_helper_reset_mixers(phys_enc);''',
        '''\tctl->ops.reset(ctl);
\tctl->ops.clear_pending_flush(ctl);

\tdpu_encoder_helper_reset_mixers(phys_enc);''',
        "dpu-cleanup-clear-stale-pending-flush",
    )
    replace_once(
        p_enc,
        '''\tif (ctl->ops.reset_intf_cfg)
\t\tctl->ops.reset_intf_cfg(ctl, &intf_cfg);

\tctl->ops.trigger_flush(ctl);
\tctl->ops.trigger_start(ctl);
\tctl->ops.clear_pending_flush(ctl);''',
        '''\tif (ctl->ops.reset_intf_cfg)
\t\tctl->ops.reset_intf_cfg(ctl, &intf_cfg);

\t/*
\t * Legacy non-Active CTL (DPU < 5, reset_intf_cfg == NULL) in video mode
\t * already disabled INTF timing; writing CTL_FLUSH here leaves unflushable
\t * orphan LM/SSPP bits stuck across subsequent modesets.
\t */
\tif (ctl->ops.reset_intf_cfg || phys_enc->intf_mode != INTF_MODE_VIDEO) {
\t\tctl->ops.trigger_flush(ctl);
\t\tctl->ops.trigger_start(ctl);
\t}
\tctl->ops.clear_pending_flush(ctl);''',
        "dpu-cleanup-skip-legacy-vid-flush",
    )

    p_vid = KDIR / "drivers/gpu/drm/msm/disp/dpu1/dpu_encoder_phys_vid.c"
    replace_once(
        p_vid,
        '''static int dpu_encoder_phys_vid_wait_for_commit_done(
\t\tstruct dpu_encoder_phys *phys_enc)
{
\tstruct dpu_hw_ctl *hw_ctl = phys_enc->hw_ctl;
\tint ret;

\tif (!hw_ctl)
\t\treturn 0;

\tret = wait_event_timeout(phys_enc->pending_kickoff_wq,
\t\t(hw_ctl->ops.get_flush_register(hw_ctl) == 0),
\t\tmsecs_to_jiffies(50));
\tif (ret <= 0) {
\t\tDPU_ERROR("vblank timeout: %x\\n", hw_ctl->ops.get_flush_register(hw_ctl));
\t\treturn -ETIMEDOUT;
\t}

\treturn 0;
}''',
        '''static int dpu_encoder_phys_vid_wait_for_commit_done(
\t\tstruct dpu_encoder_phys *phys_enc)
{
\tstruct dpu_hw_ctl *hw_ctl = phys_enc->hw_ctl;
\tu32 pending_flush;
\tint ret;

\tif (!hw_ctl)
\t\treturn 0;

\tpending_flush = hw_ctl->ops.get_pending_flush ?
\t\t\thw_ctl->ops.get_pending_flush(hw_ctl) : ~0U;

\tret = wait_event_timeout(phys_enc->pending_kickoff_wq,
\t\t!(hw_ctl->ops.get_flush_register(hw_ctl) & pending_flush),
\t\tmsecs_to_jiffies(50));
\tif (ret <= 0) {
\t\tDPU_ERROR("vblank timeout: %x (pending %x)\\n",
\t\t\t  hw_ctl->ops.get_flush_register(hw_ctl), pending_flush);
\t\treturn -ETIMEDOUT;
\t}

\treturn 0;
}''',
        "dpu-vid-wait-commit-check-pending-mask",
    )


if __name__ == "__main__":
    patch_tusb544()
    patch_dp_altmode()
    patch_qmp_combo_usb_fix()
    patch_dpu_sdm845_ctl_flush()
    patch_sdm845_audio_dp()
    patch_dp_audio_fixes()
    patch_pmi8998_tcpm()
    patch_slim_ngd()
    patch_dts()
    print("ALL SMARTISAN R1 v7.2 KERNEL PATCHES APPLIED SUCCESSFULLY!")

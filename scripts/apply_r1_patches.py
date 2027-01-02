#!/usr/bin/env python3
"""Apply Smartisan R1 (trident) Linux 7.1 kernel patches:
1. Audio fixes:
   - Fix qcom-ngd-ctrl PDR/workqueue race so SLIMbus & WCD9340 enumerate reliably when ADSP is already up
   - Disable gpi_dma0 & delete dmas/dma-names on i2c3/i2c12 (FIFO mode); keep gpi_dma1 enabled for i2c14 (a98000.i2c has FIFO_IF_DISABLE=1)
   - Hold gpio69 (ig_iovadd_enable) + gpio8 (ig_reset) HIGH and keep vreg_l21a_2p95 always-on so intelligo@5d does not clamp i2c-12 low
   - Fix QUATERNARY_MI2S RX/TX sd-lines (RX=0, TX=1 per factory dtbo)
   - Enable stereo dual MAX98927 (Left @ 0x39 + Right @ 0x3a) with sound-name-prefix
2. USB-C DisplayPort Alt Mode (4K60):
   - Extend tusb1046.c with ti,tusb544 support (reg 0x0A HPDIN_OVERRIDE + reg 0x13 AUX_SBU_OVR + board AUX/DP GPIOs)
   - Fix displayport.c dp_altmode_configured() to route mux BEFORE firing HPD=1 and prefer Pin C (4-lane DP)
   - Add PMI8998 SMB2 Type-C + PDPHY TCPM backend to qcom_pmic_tcpm
   - Wire mdss_dp (4 lanes + #sound-dai-cells=<0>) + DisplayPort Playback audio DAI + usb_1_qmpphy + tusb544@10 + pmi8998_typec (0x1300 + 0x1700) in DTS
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

    # Add gpio/consumer header & TUSB544 registers
    replace_once(
        p,
        '#include <linux/mutex.h>\n\n#define TUSB1046_REG_GENERAL 0xa\n\n/* General register bits */\n#define TUSB1046_GENERAL_FLIPSEL BIT(2)\n#define TUSB1046_GENERAL_CTLSEL  GENMASK(1, 0)',
        '''#include <linux/mutex.h>
#include <linux/gpio/consumer.h>

#define TUSB1046_REG_GENERAL 0xa
#define TUSB544_REG_DP_AUX   0x13

/* General register bits */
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
\tstruct gpio_desc *aux_sel;
\tstruct gpio_desc *aux_en;
\tstruct gpio_desc *ti_aux_sel;
\tstruct gpio_desc *ti_aux_oe;
\tbool is_tusb544;
\tenum typec_orientation orientation;
\tunsigned long mode;

\t/* Lock General register during accesses */
\tstruct mutex general_reg_lock;
};

static int tusb544_apply_locked(struct tusb1046_priv *priv)
{
\tstruct i2c_client *client = priv->client;
\tstruct device *dev = &client->dev;
\tbool flipped = (priv->orientation == TYPEC_ORIENTATION_REVERSE);
\tbool is_dp = false;
\tint ctl, aux, ret;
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

\tctl &= ~(TUSB544_GENERAL_HPDIN_OVR | TUSB1046_GENERAL_FLIPSEL | TUSB1046_GENERAL_CTLSEL);
\tctl |= mode_bits;
\tif (flipped)
\t\tctl |= TUSB1046_GENERAL_FLIPSEL;
\tif (is_dp)
\t\tctl |= TUSB544_GENERAL_HPDIN_OVR;

\taux &= ~TUSB544_AUX_SBU_OVR_MASK;
\tif (is_dp)
\t\taux |= flipped ? TUSB544_AUX_SBU_OVR_CC2 : TUSB544_AUX_SBU_OVR_CC1;

\tdev_info(dev, "tusb544 route: mode=%lu flipped=%d ctl=0x%02x aux=0x%02x\\n",
\t\t priv->mode, flipped, ctl, aux);

\tif (is_dp) {
\t\t/* Drive board DP/AUX mux GPIOs BEFORE enabling TUSB544 & HPD */
\t\tif (priv->uart_sel)
\t\t\tgpiod_set_value_cansleep(priv->uart_sel, 0);
\t\tif (priv->dp_sw)
\t\t\tgpiod_set_value_cansleep(priv->dp_sw, 1);
\t\tif (priv->ti_aux_oe)
\t\t\tgpiod_set_value_cansleep(priv->ti_aux_oe, 0);
\t\tif (priv->ti_aux_sel)
\t\t\tgpiod_set_value_cansleep(priv->ti_aux_sel, 1);
\t\tif (priv->aux_en)
\t\t\tgpiod_set_value_cansleep(priv->aux_en, 0);
\t\t/* Verified live on Smartisan R1: gpio51=0 for CC2 (reverse), 1 for CC1 (normal) */
\t\tif (priv->aux_sel)
\t\t\tgpiod_set_value_cansleep(priv->aux_sel, flipped ? 0 : 1);

\t\tret = i2c_smbus_write_byte_data(client, TUSB1046_REG_GENERAL, ctl);
\t\tif (ret)
\t\t\treturn ret;
\t\treturn i2c_smbus_write_byte_data(client, TUSB544_REG_DP_AUX, aux);
\t} else {
\t\t/* Revert AUX override first before clearing FLIPSEL/mode */
\t\tret = i2c_smbus_write_byte_data(client, TUSB544_REG_DP_AUX, aux);
\t\tif (ret)
\t\t\treturn ret;
\t\tret = i2c_smbus_write_byte_data(client, TUSB1046_REG_GENERAL, ctl);
\t\tif (priv->dp_sw)
\t\t\tgpiod_set_value_cansleep(priv->dp_sw, 0);
\t\tif (priv->ti_aux_sel)
\t\t\tgpiod_set_value_cansleep(priv->ti_aux_sel, 0);
\t\treturn ret;
\t}
}''',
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
\tif (priv->is_tusb544) {
\t\tpriv->dvdd_en = devm_gpiod_get_optional(dev, "dvdd-en", GPIOD_OUT_HIGH);
\t\tif (IS_ERR(priv->dvdd_en))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->dvdd_en),
\t\t\t\t\t     "failed to get dvdd-en gpio\\n");
\t\tpriv->dp_sw = devm_gpiod_get_optional(dev, "dp-sw", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->dp_sw))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->dp_sw),
\t\t\t\t\t     "failed to get dp-sw gpio\\n");
\t\tpriv->uart_sel = devm_gpiod_get_optional(dev, "uart-sel", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->uart_sel))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->uart_sel),
\t\t\t\t\t     "failed to get uart-sel gpio\\n");
\t\tpriv->aux_sel = devm_gpiod_get_optional(dev, "aux-sel", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->aux_sel))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->aux_sel),
\t\t\t\t\t     "failed to get aux-sel gpio\\n");
\t\tpriv->aux_en = devm_gpiod_get_optional(dev, "aux-en", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->aux_en))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->aux_en),
\t\t\t\t\t     "failed to get aux-en gpio\\n");
\t\tpriv->ti_aux_sel = devm_gpiod_get_optional(dev, "ti-aux-sel", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->ti_aux_sel))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->ti_aux_sel),
\t\t\t\t\t     "failed to get ti-aux-sel gpio\\n");
\t\tpriv->ti_aux_oe = devm_gpiod_get_optional(dev, "ti-aux-oe", GPIOD_OUT_LOW);
\t\tif (IS_ERR(priv->ti_aux_oe))
\t\t\treturn dev_err_probe(dev, PTR_ERR(priv->ti_aux_oe),
\t\t\t\t\t     "failed to get ti-aux-oe gpio\\n");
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

    # 1. Prefer 4-lane DP Pin Assignment C when available (even if dock sets PREFER_MULTI_FUNC; USB 2.0 still works!)
    replace_once(
        p,
        '''\tif (!DP_CONF_GET_PIN_ASSIGN(dp->data.conf)) {
\t\t/* Is USB together with DP preferred */
\t\tif (dp->data.status & DP_STATUS_PREFER_MULTI_FUNC &&
\t\t    pin_assign & DP_PIN_ASSIGN_MULTI_FUNC_MASK)
\t\t\tpin_assign &= DP_PIN_ASSIGN_MULTI_FUNC_MASK;
\t\telse if (pin_assign & DP_PIN_ASSIGN_DP_ONLY_MASK) {''',
        '''\tif (!DP_CONF_GET_PIN_ASSIGN(dp->data.conf)) {
\t\t/* Prefer 4-lane DP Pin Assignment C for reliable 4K/TV output (USB 2.0 remains active) */
\t\tif (pin_assign & BIT(DP_PIN_ASSIGN_C))
\t\t\tpin_assign = BIT(DP_PIN_ASSIGN_C);
\t\telse if (dp->data.status & DP_STATUS_PREFER_MULTI_FUNC &&
\t\t    pin_assign & DP_PIN_ASSIGN_MULTI_FUNC_MASK)
\t\t\tpin_assign &= DP_PIN_ASSIGN_MULTI_FUNC_MASK;
\t\telse if (pin_assign & DP_PIN_ASSIGN_DP_ONLY_MASK) {''',
        "dp-altmode-prefer-pin-c",
    )

    # 2. Route Type-C mux (TUSB544 + AUX GPIOs + QMPPHY) BEFORE signaling HPD=1 to msm_dp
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

\t/* Route external mux/redriver (TUSB544) and AUX GPIOs BEFORE asserting HPD to DRM */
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
    replace_once(
        dts,
        '''&i2c14 {
    status = "okay";
    clock-frequency = <400000>;''',
        '''&i2c14 {
    status = "okay";
    clock-frequency = <400000>;

    tusb544: typec-mux@10 {
        compatible = "ti,tusb544";
        reg = <0x10>;
        orientation-switch;
        mode-switch;
        dvdd-en-gpios = <&tlmm 36 GPIO_ACTIVE_HIGH>;
        dp-sw-gpios = <&tlmm 88 GPIO_ACTIVE_HIGH>;
        uart-sel-gpios = <&tlmm 103 GPIO_ACTIVE_HIGH>;
        aux-sel-gpios = <&tlmm 51 GPIO_ACTIVE_HIGH>;
        aux-en-gpios = <&tlmm 43 GPIO_ACTIVE_HIGH>;
        ti-aux-sel-gpios = <&tlmm 86 GPIO_ACTIVE_HIGH>;
        ti-aux-oe-gpios = <&tlmm 87 GPIO_ACTIVE_HIGH>;

        port {
            tusb544_in: endpoint {
                remote-endpoint = <&pmi8998_typec_sbu_out>;
            };
        };
    };''',
        "dts-tusb544",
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
    vdda-phy-supply = <&vdda_usb1_ss_core>;   // 880mV
    vdda-pll-supply = <&vreg_l26a_1p2>;       // 1.2V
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

    # 2. dp_audio.c (upstream d858770e86e7 / 0148 + trace log):
    #    Return 0 instead of -EINVAL when cable is disconnected so PipeWire keeps the profile.
    p_dp = KDIR / "drivers/gpu/drm/msm/dp/dp_audio.c"
    replace_once(
        p_dp,
        '''\tif (!msm_dp_display->power_on) {
\t\trc = -EINVAL;
\t\tgoto end;
\t}''',
        '''\tif (!msm_dp_display->power_on)
\t\tgoto end;''',
        "dp-audio-unplugged-ret0",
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


if __name__ == "__main__":
    patch_tusb544()
    patch_dp_altmode()
    patch_sdm845_audio_dp()
    patch_dp_audio_fixes()
    patch_pmi8998_tcpm()
    patch_slim_ngd()
    patch_dts()
    print("ALL SMARTISAN R1 AUDIO + DP + SIDE KEY PATCHES APPLIED SUCCESSFULLY!")

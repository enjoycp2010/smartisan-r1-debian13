#!/usr/bin/env python3
"""Apply Smartisan R1 (trident) Linux 7.1 kernel patches:
1. Audio fixes:
   - Fix qcom-ngd-ctrl PDR/workqueue race so SLIMbus & WCD9340 enumerate reliably when ADSP is already up
   - Disable gpi_dma0 & delete dmas/dma-names on i2c3/i2c12 (FIFO mode); keep gpi_dma1 enabled for i2c14 (a98000.i2c has FIFO_IF_DISABLE=1)
   - Hold gpio69 (ig_iovadd_enable) + gpio8 (ig_reset) HIGH and keep vreg_l21a_2p95 always-on so intelligo@5d does not clamp i2c-12 low
   - Fix QUATERNARY_MI2S RX/TX sd-lines (RX=0, TX=1 per factory dtbo)
   - Enable stereo dual MAX98927 (Left @ 0x39 + Right @ 0x3a) with sound-name-prefix
2. USB-C DisplayPort Alt Mode (4K60):
   - Extend tusb1046.c with ti,tusb544 support (reg 0x0A HPDIN_OVERRIDE + reg 0x13 AUX_SBU_OVR)
   - Add PMI8998 SMB2 Type-C + PDPHY TCPM backend to qcom_pmic_tcpm
   - Wire mdss_dp (4 lanes) + usb_1_qmpphy + tusb544@10 + pmi8998_typec (0x1300 + 0x1700) in DTS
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
\t\tret = i2c_smbus_write_byte_data(client, TUSB1046_REG_GENERAL, ctl);
\t\tif (ret)
\t\t\treturn ret;
\t\treturn i2c_smbus_write_byte_data(client, TUSB544_REG_DP_AUX, aux);
\t} else {
\t\t/* Revert AUX override first before clearing FLIPSEL/mode */
\t\tret = i2c_smbus_write_byte_data(client, TUSB544_REG_DP_AUX, aux);
\t\tif (ret)
\t\t\treturn ret;
\t\treturn i2c_smbus_write_byte_data(client, TUSB1046_REG_GENERAL, ctl);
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

    # 6. Wire PMI8998 Type-C + PDPHY (0x1300 + 0x1700), usb_1_qmpphy, and mdss_dp (4K60)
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


if __name__ == "__main__":
    patch_tusb544()
    patch_pmi8998_tcpm()
    patch_slim_ngd()
    patch_dts()
    print("ALL SMARTISAN R1 AUDIO + DP PATCHES APPLIED SUCCESSFULLY!")

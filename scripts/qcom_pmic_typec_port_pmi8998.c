// SPDX-License-Identifier: GPL-2.0
/*
 * Qualcomm PMI8998 SMB2 USB Type-C port backend for qcom_pmic_tcpm.
 *
 * PMI8998 integrates a Gen1 hardware Type-C controller inside USBIN (0x1300)
 * paired with a PM8150B-compatible USB PDPHY at 0x1700. This backend exposes
 * the 0x1300 registers to Linux TCPM so Power Delivery and DisplayPort Alt Mode
 * work seamlessly with qcom_pmic_typec_pdphy.
 */

#include <linux/bits.h>
#include <linux/delay.h>
#include <linux/err.h>
#include <linux/interrupt.h>
#include <linux/kernel.h>
#include <linux/platform_device.h>
#include <linux/regmap.h>
#include <linux/regulator/consumer.h>
#include <linux/slab.h>
#include <linux/usb/tcpm.h>

#include "qcom_pmic_typec.h"
#include "qcom_pmic_typec_port.h"

/* PMI8998 USBIN Type-C registers (base 0x1300) */
#define PMI8998_TYPEC_STATUS_1_REG			0x0B
#define   UFP_TYPEC_MASK				GENMASK(7, 5)
#define   UFP_TYPEC_RDSTD_BIT				BIT(7)
#define   UFP_TYPEC_RD1P5_BIT				BIT(6)
#define   UFP_TYPEC_RD3P0_BIT				BIT(5)

#define PMI8998_TYPEC_STATUS_2_REG			0x0C
#define   DFP_TYPEC_MASK				GENMASK(3, 0)
#define   DFP_RD_OPEN_BIT				BIT(3)
#define   DFP_RD_RA_VCONN_BIT				BIT(2)
#define   DFP_RD_RD_BIT					BIT(1)
#define   DFP_RA_RA_BIT					BIT(0)

#define PMI8998_TYPEC_STATUS_4_REG			0x0E
#define   UFP_DFP_MODE_STATUS_BIT			BIT(7)
#define   TYPEC_VBUS_STATUS_BIT				BIT(6)
#define   TYPEC_VBUS_ERROR_STATUS_BIT			BIT(5)
#define   TYPEC_DEBOUNCE_DONE_STATUS_BIT		BIT(4)
#define   CC_ORIENTATION_BIT				BIT(1)
#define   CC_ATTACHED_BIT				BIT(0)

#define PMI8998_TYPEC_SW_CTRL_REG			0x68
#define   VCONN_EN_ORIENTATION_BIT			BIT(6)
#define   VCONN_EN_SRC_BIT				BIT(4)
#define   VCONN_EN_VALUE_BIT				BIT(3)
#define   TYPEC_POWER_ROLE_CMD_MASK			GENMASK(2, 0)
#define   UFP_EN_CMD_BIT				BIT(2)
#define   DFP_EN_CMD_BIT				BIT(1)
#define   TYPEC_DISABLE_CMD_BIT				BIT(0)

struct pmi8998_typec_port {
	struct device		*dev;
	struct tcpm_port	*tcpm_port;
	struct regmap		*regmap;
	u32			base;
	int			irq;
	struct regulator	*vdd_vbus;
	bool			vbus_enabled;
	struct mutex		vbus_lock;
	spinlock_t		lock;
};

static inline struct pmi8998_typec_port *to_pmi8998_port(struct pmic_typec *tcpm)
{
	return (struct pmi8998_typec_port *)tcpm->pmic_typec_port;
}

static irqreturn_t pmi8998_typec_port_isr(int irq, void *dev_id)
{
	struct pmi8998_typec_port *port = dev_id;

	if (port->tcpm_port) {
		tcpm_vbus_change(port->tcpm_port);
		tcpm_cc_change(port->tcpm_port);
	}

	return IRQ_HANDLED;
}

static int pmi8998_port_vbus_detect(struct pmi8998_typec_port *port)
{
	unsigned int stat4 = 0;

	if (regmap_read(port->regmap, port->base + PMI8998_TYPEC_STATUS_4_REG, &stat4))
		return 0;

	return !!(stat4 & TYPEC_VBUS_STATUS_BIT);
}

static int pmi8998_port_get_vbus(struct tcpc_dev *tcpc)
{
	struct pmi8998_typec_port *port = to_pmi8998_port(tcpc_to_tcpm(tcpc));
	int ret;

	mutex_lock(&port->vbus_lock);
	ret = port->vbus_enabled || pmi8998_port_vbus_detect(port);
	mutex_unlock(&port->vbus_lock);

	return ret;
}

static int pmi8998_port_set_vbus(struct tcpc_dev *tcpc, bool on, bool sink)
{
	struct pmic_typec *tcpm = tcpc_to_tcpm(tcpc);
	struct pmi8998_typec_port *port = to_pmi8998_port(tcpm);
	int ret = 0;

	mutex_lock(&port->vbus_lock);
	if (port->vbus_enabled == on)
		goto out;

	if (port->vdd_vbus) {
		ret = on ? regulator_enable(port->vdd_vbus)
			 : regulator_disable(port->vdd_vbus);
		if (ret)
			goto out;
	}

	port->vbus_enabled = on;
	if (tcpm->tcpm_port)
		tcpm_vbus_change(tcpm->tcpm_port);

out:
	mutex_unlock(&port->vbus_lock);
	return ret;
}

static int pmi8998_port_get_cc(struct tcpc_dev *tcpc,
			       enum typec_cc_status *cc1,
			       enum typec_cc_status *cc2)
{
	struct pmi8998_typec_port *port = to_pmi8998_port(tcpc_to_tcpm(tcpc));
	unsigned int stat4 = 0, val = 0;
	enum typec_cc_status active_cc = TYPEC_CC_OPEN;
	int ret;

	*cc1 = TYPEC_CC_OPEN;
	*cc2 = TYPEC_CC_OPEN;

	ret = regmap_read(port->regmap, port->base + PMI8998_TYPEC_STATUS_4_REG, &stat4);
	if (ret)
		return ret;

	if (!(stat4 & CC_ATTACHED_BIT) || !(stat4 & TYPEC_DEBOUNCE_DONE_STATUS_BIT))
		return 0;

	if (stat4 & UFP_DFP_MODE_STATUS_BIT) {
		/* We are Source (DFP); inspect partner Rd/Ra in STATUS_2 */
		ret = regmap_read(port->regmap, port->base + PMI8998_TYPEC_STATUS_2_REG, &val);
		if (ret)
			return ret;

		switch (val & DFP_TYPEC_MASK) {
		case DFP_RA_RA_BIT:
			*cc1 = TYPEC_CC_RA;
			*cc2 = TYPEC_CC_RA;
			return 0;
		case DFP_RD_RA_VCONN_BIT:
			*cc1 = TYPEC_CC_RA;
			*cc2 = TYPEC_CC_RA;
			active_cc = TYPEC_CC_RD;
			break;
		case DFP_RD_RD_BIT:
			*cc1 = TYPEC_CC_RD;
			*cc2 = TYPEC_CC_RD;
			return 0;
		case DFP_RD_OPEN_BIT:
		default:
			active_cc = TYPEC_CC_RD;
			break;
		}
	} else {
		/* We are Sink (UFP); inspect partner Rp in STATUS_1 */
		ret = regmap_read(port->regmap, port->base + PMI8998_TYPEC_STATUS_1_REG, &val);
		if (ret)
			return ret;

		if (val & UFP_TYPEC_RD3P0_BIT)
			active_cc = TYPEC_CC_RP_3_0;
		else if (val & UFP_TYPEC_RD1P5_BIT)
			active_cc = TYPEC_CC_RP_1_5;
		else
			active_cc = TYPEC_CC_RP_DEF;
	}

	if (stat4 & CC_ORIENTATION_BIT)
		*cc2 = active_cc;
	else
		*cc1 = active_cc;

	return 0;
}

static int pmi8998_port_set_cc(struct tcpc_dev *tcpc, enum typec_cc_status cc)
{
	struct pmi8998_typec_port *port = to_pmi8998_port(tcpc_to_tcpm(tcpc));
	unsigned int mode;
	unsigned long flags;
	int ret;

	switch (cc) {
	case TYPEC_CC_OPEN:
		mode = TYPEC_DISABLE_CMD_BIT;
		break;
	case TYPEC_CC_RD:
		mode = UFP_EN_CMD_BIT;
		break;
	case TYPEC_CC_RP_DEF:
	case TYPEC_CC_RP_1_5:
	case TYPEC_CC_RP_3_0:
		mode = DFP_EN_CMD_BIT;
		break;
	default:
		return -EINVAL;
	}

	spin_lock_irqsave(&port->lock, flags);
	ret = regmap_update_bits(port->regmap, port->base + PMI8998_TYPEC_SW_CTRL_REG,
				 TYPEC_POWER_ROLE_CMD_MASK, mode);
	spin_unlock_irqrestore(&port->lock, flags);

	return ret;
}

static int pmi8998_port_set_polarity(struct tcpc_dev *tcpc,
				     enum typec_cc_polarity polarity)
{
	/* PMI8998 hardware Type-C block senses polarity automatically */
	return 0;
}

static int pmi8998_port_set_vconn(struct tcpc_dev *tcpc, bool on)
{
	struct pmi8998_typec_port *port = to_pmi8998_port(tcpc_to_tcpm(tcpc));
	unsigned int stat4 = 0, val = 0, mask;
	unsigned long flags;
	int ret;

	spin_lock_irqsave(&port->lock, flags);
	ret = regmap_read(port->regmap, port->base + PMI8998_TYPEC_STATUS_4_REG, &stat4);
	if (ret)
		goto out;

	mask = VCONN_EN_ORIENTATION_BIT | VCONN_EN_SRC_BIT | VCONN_EN_VALUE_BIT;
	if (on) {
		val = VCONN_EN_SRC_BIT | VCONN_EN_VALUE_BIT;
		if (stat4 & CC_ORIENTATION_BIT)
			val |= VCONN_EN_ORIENTATION_BIT;
	}

	ret = regmap_update_bits(port->regmap, port->base + PMI8998_TYPEC_SW_CTRL_REG,
				 mask, val);
out:
	spin_unlock_irqrestore(&port->lock, flags);
	return ret;
}

static int pmi8998_port_start_toggling(struct tcpc_dev *tcpc,
				       enum typec_port_type port_type,
				       enum typec_cc_status cc)
{
	struct pmi8998_typec_port *port = to_pmi8998_port(tcpc_to_tcpm(tcpc));
	unsigned int mode = 0; /* 0 = DRP hardware toggling */
	unsigned long flags;
	int ret;

	if (port_type == TYPEC_PORT_SRC)
		mode = DFP_EN_CMD_BIT;
	else if (port_type == TYPEC_PORT_SNK)
		mode = UFP_EN_CMD_BIT;

	spin_lock_irqsave(&port->lock, flags);
	ret = regmap_update_bits(port->regmap, port->base + PMI8998_TYPEC_SW_CTRL_REG,
				 TYPEC_POWER_ROLE_CMD_MASK, mode);
	spin_unlock_irqrestore(&port->lock, flags);

	return ret;
}

static int pmi8998_port_start(struct pmic_typec *tcpm, struct tcpm_port *tcpm_port)
{
	struct pmi8998_typec_port *port = to_pmi8998_port(tcpm);

	port->tcpm_port = tcpm_port;
	enable_irq(port->irq);
	/* Notify initial state if cable is already attached at boot */
	tcpm_vbus_change(tcpm_port);
	tcpm_cc_change(tcpm_port);
	return 0;
}

static void pmi8998_port_stop(struct pmic_typec *tcpm)
{
	struct pmi8998_typec_port *port = to_pmi8998_port(tcpm);

	disable_irq(port->irq);
	port->tcpm_port = NULL;
}

int qcom_pmic_typec_port_pmi8998_probe(struct platform_device *pdev,
				       struct pmic_typec *tcpm,
				       struct regmap *regmap,
				       u32 base)
{
	struct device *dev = &pdev->dev;
	struct pmi8998_typec_port *port;
	int irq, ret;

	port = devm_kzalloc(dev, sizeof(*port), GFP_KERNEL);
	if (!port)
		return -ENOMEM;

	mutex_init(&port->vbus_lock);
	spin_lock_init(&port->lock);

	port->vdd_vbus = devm_regulator_get_optional(dev, "vdd-vbus");
	if (IS_ERR(port->vdd_vbus)) {
		if (PTR_ERR(port->vdd_vbus) == -ENODEV)
			port->vdd_vbus = NULL;
		else
			return PTR_ERR(port->vdd_vbus);
	}

	irq = platform_get_irq_byname(pdev, "type-c-change");
	if (irq < 0)
		return irq;

	port->dev = dev;
	port->regmap = regmap;
	port->base = base;
	port->irq = irq;

	ret = devm_request_threaded_irq(dev, irq, NULL, pmi8998_typec_port_isr,
					IRQF_ONESHOT | IRQF_NO_AUTOEN,
					"type-c-change", port);
	if (ret)
		return ret;

	tcpm->pmic_typec_port = (struct pmic_typec_port *)port;
	tcpm->tcpc.get_vbus = pmi8998_port_get_vbus;
	tcpm->tcpc.set_vbus = pmi8998_port_set_vbus;
	tcpm->tcpc.get_cc = pmi8998_port_get_cc;
	tcpm->tcpc.set_cc = pmi8998_port_set_cc;
	tcpm->tcpc.set_polarity = pmi8998_port_set_polarity;
	tcpm->tcpc.set_vconn = pmi8998_port_set_vconn;
	tcpm->tcpc.start_toggling = pmi8998_port_start_toggling;
	tcpm->port_start = pmi8998_port_start;
	tcpm->port_stop = pmi8998_port_stop;

	dev_info(dev, "PMI8998 Type-C TCPM port initialized at 0x%x\n", base);
	return 0;
}

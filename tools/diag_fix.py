"""Diagnostics for the lamp link, visible over WiFi in /api/events."""
import sys

Z = "main/zigbee.c"


def swap(text, old, new, name):
    n = text.count(old)
    if n != 1:
        sys.exit(f"{name}: expected 1 match, found {n}:\n{old}")
    return text.replace(old, new)


z = open(Z, encoding="utf-8").read()

z = swap(z, '''    default:
        ESP_LOGD(TAG, "ZDO signal: %s (0x%x), status: %s",
                 esp_zb_zdo_signal_to_string(sig), sig, esp_err_to_name(err));
        break;''', '''    case ESP_ZB_ZDO_SIGNAL_LEAVE_INDICATION: {
        esp_zb_zdo_signal_leave_indication_params_t *l = esp_zb_app_signal_get_params(p_sg_p);
        event_log("DIAG leave 0x%04hx rejoin=%u", l->short_addr, l->rejoin);
        break;
    }
    case ESP_ZB_ZDO_SIGNAL_DEVICE_AUTHORIZED: {
        esp_zb_zdo_signal_device_authorized_params_t *a = esp_zb_app_signal_get_params(p_sg_p);
        event_log("DIAG auth 0x%04hx type=%u status=%u", a->short_addr, a->authorization_type, a->authorization_status);
        break;
    }
    case ESP_ZB_ZDO_SIGNAL_DEVICE_UPDATE: {
        esp_zb_zdo_signal_device_update_params_t *u = esp_zb_app_signal_get_params(p_sg_p);
        event_log("DIAG update 0x%04hx status=%u tc=%u", u->short_addr, u->status, u->tc_action);
        break;
    }
    case ESP_ZB_ZDO_DEVICE_UNAVAILABLE: {
        esp_zb_zdo_device_unavailable_params_t *d = esp_zb_app_signal_get_params(p_sg_p);
        event_log("DIAG unavailable 0x%04hx", d->short_addr);
        break;
    }
    default:
        event_log("DIAG signal %s (0x%x) %s", esp_zb_zdo_signal_to_string(sig), sig, esp_err_to_name(err));
        break;''', "diag_signals")

z = swap(z, '''            ESP_LOGI(TAG, "Default resp OK from 0x%04hx cluster 0x%04x cmd 0x%02x",
                     m->info.src_address.u.short_addr, m->info.cluster, m->resp_to_cmd);''', '''            event_log("DIAG svar OK 0x%04hx kluster 0x%04x kmd 0x%02x",
                      m->info.src_address.u.short_addr, m->info.cluster, m->resp_to_cmd);''', "diag_resp")

z = swap(z, '''/* Replies from lamps: shows whether a command actually reached them. */
static esp_err_t zb_action_handler(''', '''/* APS delivery result of every command we send (unicast: acknowledged or not). */
static void zb_send_status(esp_zb_zcl_command_send_status_message_t m)
{
    event_log("DIAG skickat 0x%04hx tsn %u: %s", m.dst_addr.u.short_addr, m.tsn, esp_err_to_name(m.status));
}

/* Replies from lamps: shows whether a command actually reached them. */
static esp_err_t zb_action_handler(''', "diag_send_fn")

z = swap(z, '''    esp_zb_core_action_handler_register(zb_action_handler);''', '''    esp_zb_core_action_handler_register(zb_action_handler);
    esp_zb_zcl_command_send_status_handler_register(zb_send_status);''', "diag_send_reg")

z = swap(z, '''    esp_zb_init(&zb_cfg);''', '''    esp_zb_init(&zb_cfg);
    /* TRADFRI LED drivers never finish the Zigbee 3.0 trust center link key
     * exchange (DEVICE_AUTHORIZED type 1 status 1 = timeout) and were removed
     * from the network 15 s after every join. Let them stay. */
    esp_zb_secur_link_key_exchange_required_set(false);''', "tclk")

# Remotes: back to the original group binding. Group frames do arrive once
# the drivers stay in the network, and IKEA remotes only work bound to a group.
z = swap(z, '''    s_rb_per_lamp = true;    /* bind straight to the lamps: acknowledged unicast instead of a group broadcast */''',
         '''    s_rb_per_lamp = false;   /* IKEA remotes send to their room's group */''', "group_bind")
z = swap(z, '''            remote_unbind_group(dev, room);   /* group frames get lost, see radio_priority_apply() */
''', '', "no_unbind")

# Default radio levels that keep WiFi working (2 or 3 for txrx starves it).
z = swap(z, '''    uint8_t txrx = 2, txrx_at = 3;''', '''    uint8_t txrx = 1, txrx_at = 3;''', "coex_default")

open(Z, "w", encoding="utf-8", newline="\n").write(z)
print("diagnostics applied")

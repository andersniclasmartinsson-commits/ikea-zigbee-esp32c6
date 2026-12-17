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
        event_log("DIAG update 0x%04hx status=%u tc=%u via 0x%04hx", u->short_addr, u->status, u->tc_action,
                  u->parent_short);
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

# Remote presses: the board hears them too and repeats them to the lamps.
RELAY = '''/* ---------- remote presses seen by this board ----------
 * The board joins the group of every room with a remote, so it hears the
 * remote's group commands as well. It repeats each one to the room's lamps by
 * acknowledged unicast, so a lamp that missed the broadcast still follows.
 * The repeat carries explicit values: a lamp that already acted on the
 * broadcast does not act twice. */
static void own_group_join(int room)
{
    if (room >= 1 && room <= MAX_ROOM) {
        esp_err_t e = esp_zb_aps_group_table_add_group((uint16_t)room, APP_ENDPOINT);
        ESP_LOGI(TAG, "Own group %d: %s", room, esp_err_to_name(e));
    }
}

static void own_groups_join(void)
{
    for (int i = 0; i < s_device_count; i++) {
        if (s_devices[i].type == DEV_REMOTE && s_devices[i].room) {
            own_group_join(s_devices[i].room);
        }
    }
}

static int64_t s_relay_us[MAX_ROOM + 1];      /* last repeated command, esp_timer us */
static int8_t  s_relay_on[MAX_ROOM + 1];
static int16_t s_relay_level[MAX_ROOM + 1];

/* The room before this press. Lamp reports lag behind quick presses, so a
 * command repeated in the last 3 s counts first. */
static void room_now(int room, int *on, int *level)
{
    int sum = 0, n = 0;
    *on = 0;
    FOR_EACH_ROOM_LAMP(room, i) {
        if (s_state[i].on == 1) {
            *on = 1;
        }
        if (s_state[i].level) {
            sum += s_state[i].level;
            n++;
        }
    }
    *level = n ? sum / n : 254;
    if (s_relay_us[room] && esp_timer_get_time() - s_relay_us[room] < 3000000) {
        *on = s_relay_on[room];
        *level = s_relay_level[room];
    }
}

static void relay_onoff(int room, int on, int level)
{
    esp_zb_zcl_on_off_cmd_t c = {0};
    c.on_off_cmd_id = on ? ESP_ZB_ZCL_CMD_ON_OFF_ON_ID : ESP_ZB_ZCL_CMD_ON_OFF_OFF_ID;
    FOR_EACH_ROOM_LAMP(room, i) {
        target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
        esp_zb_zcl_on_off_cmd_req(&c);
    }
    s_relay_us[room] = esp_timer_get_time();
    s_relay_on[room] = (int8_t)on;
    s_relay_level[room] = (int16_t)level;
    room_pending_set(room, on, -1, -1);
}

static void relay_level(int room, int level, uint16_t transition)
{
    esp_zb_zcl_move_to_level_cmd_t c = {0};
    c.level = (uint8_t)level;
    c.transition_time = transition;
    FOR_EACH_ROOM_LAMP(room, i) {
        target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
        esp_zb_zcl_level_move_to_level_with_onoff_cmd_req(&c);
    }
    s_relay_us[room] = esp_timer_get_time();
    s_relay_on[room] = 1;
    s_relay_level[room] = (int16_t)level;
    room_pending_set(room, 1, level, -1);
}

static bool remote_relay(const esp_zb_apsde_data_ind_t *ind, int room)
{
    if (ind->dst_addr_mode == 0x01) {
        room = ind->dst_short_addr;               /* group frame: the group is the room */
    }
    /* only standard cluster commands, client to server */
    if (room < 1 || room > MAX_ROOM || ind->asdu_length < 3 || (ind->asdu[0] & 0x0F) != 0x01) {
        return false;
    }
    uint8_t cmd = ind->asdu[2];
    const uint8_t *pl = ind->asdu + 3;
    uint32_t n = ind->asdu_length - 3;
    int on, level;
    room_now(room, &on, &level);
    if (ind->cluster_id == ESP_ZB_ZCL_CLUSTER_ID_ON_OFF) {
        if (cmd == 0x00 || cmd == 0x40) {
            relay_onoff(room, 0, level);
        } else if (cmd == 0x01 || cmd == 0x41 || cmd == 0x42) {
            relay_onoff(room, 1, level);
        } else if (cmd == 0x02) {
            relay_onoff(room, !on, level);
        } else {
            return false;
        }
    } else if (ind->cluster_id != ESP_ZB_ZCL_CLUSTER_ID_LEVEL_CONTROL) {
        return false;
    } else if ((cmd == 0x00 || cmd == 0x04) && n >= 3) {          /* move to level */
        relay_level(room, pl[0] ? pl[0] : 1, (uint16_t)(pl[1] | (pl[2] << 8)));
    } else if ((cmd == 0x02 || cmd == 0x06) && n >= 4) {          /* step: dim button clicked */
        int target = pl[0] == 0 ? level + pl[1] : level - pl[1];
        if (target > 254) {
            target = 254;
        }
        if (target <= 1 && pl[0] != 0 && cmd == 0x06) {
            relay_onoff(room, 0, 1);              /* stepping down to the minimum switches off */
        } else {
            relay_level(room, target < 1 ? 1 : target, (uint16_t)(pl[2] | (pl[3] << 8)));
        }
    } else if ((cmd == 0x01 || cmd == 0x05) && n >= 2) {          /* move: dim button held */
        esp_zb_zcl_level_move_cmd_t c = {0};
        c.move_mode = pl[0];
        c.rate = pl[1];
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
            if (cmd == 0x05) {
                esp_zb_zcl_level_move_with_onoff_cmd_req(&c);
            } else {
                esp_zb_zcl_level_move_cmd_req(&c);
            }
        }
        s_relay_us[room] = 0;                     /* level unknown until the lamps report */
    } else if (cmd == 0x03 || cmd == 0x07) {                      /* stop: dim button released */
        esp_zb_zcl_level_stop_cmd_t c = {0};
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
            esp_zb_zcl_level_stop_cmd_req(&c);
        }
        s_relay_us[room] = 0;
    } else {
        return false;
    }
    event_log("Kumanda -> rum %d: kluster 0x%04x kmd 0x%02x vidare till lamporna", room, ind->cluster_id, cmd);
    return true;
}

/* Devices this board hears directly; rel 1 = child (a remote that chose this board as parent). */
static void nbr_dump_cb(uint8_t unused)
{
    esp_zb_nwk_info_iterator_t it = ESP_ZB_NWK_INFO_ITERATOR_INIT;
    esp_zb_nwk_neighbor_info_t nb;
    while (esp_zb_nwk_get_next_neighbor(&it, &nb) == ESP_OK) {
        event_log("DIAG granne 0x%04hx typ %u rel %u lqi %u rssi %d", nb.short_addr, nb.device_type,
                  nb.relationship, nb.lqi, nb.rssi);
    }
    esp_zb_scheduler_alarm((esp_zb_callback_t)nbr_dump_cb, 0, 120000);
}

'''
z = swap(z, '''#include "aps/esp_zigbee_aps.h"''', '''#include "aps/esp_zigbee_aps.h"
#include "nwk/esp_zigbee_nwk.h"''', "nwk_include")
z = swap(z, '''static void remote_unbind_group(const device_t *dev, uint8_t room)
{''', RELAY + '''static void remote_unbind_group(const device_t *dev, uint8_t room)
{''', "relay_helpers")
z = swap(z, '''    ESP_LOGD(TAG, "APS ind: st %d from 0x%04hx ep %d -> mode %d addr 0x%04hx ep %d cluster 0x%04x len %lu: %s",
             ind.status, ind.src_short_addr, ind.src_endpoint, ind.dst_addr_mode, ind.dst_short_addr,
             ind.dst_endpoint, ind.cluster_id, (unsigned long)ind.asdu_length, hex);''', '''    int src = -1;
    for (int i = 0; i < s_device_count; i++) {
        if (s_devices[i].short_addr == ind.src_short_addr) {
            src = i;
        }
    }
    if (src < 0 || s_devices[src].type != DEV_LAMP) {
        event_log("DIAG aps 0x%04hx p%04x -> %s0x%04hx kl 0x%04x lqi %d: %.24s", ind.src_short_addr, ind.profile_id,
                  ind.dst_addr_mode == 0x01 ? "grupp " : "", ind.dst_short_addr, ind.cluster_id, ind.lqi, hex);
    }
    if (src >= 0 && s_devices[src].type == DEV_REMOTE && ind.status == 0 && ind.profile_id != 0
        && remote_relay(&ind, s_devices[src].room)) {
        return true;
    }''', "aps_log_relay")
z = swap(z, '''    s_rb_per_lamp = false;   /* IKEA remotes send to their room's group */''',
         '''    s_rb_per_lamp = false;   /* IKEA remotes send to their room's group */
    own_group_join(s_devices[idx].room);''', "own_group_on_bind")
z = swap(z, '''            radio_priority_apply();
            event_log("Zigbee agi hazir (kanal %d)", esp_zb_get_current_channel());''', '''            radio_priority_apply();
            own_groups_join();
            esp_zb_scheduler_alarm((esp_zb_callback_t)nbr_dump_cb, 0, 60000);
            event_log("Zigbee agi hazir (kanal %d)", esp_zb_get_current_channel());''', "own_groups_boot")

open(Z, "w", encoding="utf-8", newline="\n").write(z)
print("diagnostics applied")

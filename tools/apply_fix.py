"""Radio and delivery fix for TRADFRI drivers, applied before the build.

1. 802.15.4 gets a higher coexistence priority than the default, so WiFi no
   longer drowns unacknowledged Zigbee frames (broadcasts, link status).
2. Room commands go to each lamp of the room as acknowledged unicast instead
   of one group broadcast.
3. Remotes are bound straight to the lamps of their room instead of the group.
"""
import sys

Z = "main/zigbee.c"
C = "main/CMakeLists.txt"


def swap(text, old, new, name):
    n = text.count(old)
    if n != 1:
        sys.exit(f"{name}: expected 1 match, found {n}:\n{old}")
    return text.replace(old, new)


z = open(Z, encoding="utf-8").read()

z = swap(z, '''#include "test/esp_zigbee_test_utils.h"   /* esp_zb_aps_group_table_add_group */
#include "app.h"''', '''#include "test/esp_zigbee_test_utils.h"   /* esp_zb_aps_group_table_add_group */
#include "esp_ieee802154.h"
#include "app.h"''', "include")

z = swap(z, '''    return -1;
}

/* ---------- group assignment (Zigbee context) ---------- */''', '''    return -1;
}

/* ---------- radio sharing and room delivery ----------
 * WiFi and 802.15.4 share one RF. With the default coexistence priorities
 * WiFi wins almost every time, so frames sent without acknowledgement
 * (broadcasts: group commands, link status) are lost and routers such as the
 * TRADFRI LED driver drop off the network every couple of minutes.
 * Zigbee therefore gets a higher priority, and room commands are sent to each
 * lamp of the room as acknowledged unicast instead of one group broadcast. */
static int prio_level(int v)
{
    switch (v) {
    case 0:  return IEEE802154_IDLE;
    case 1:  return IEEE802154_LOW;
    case 2:  return IEEE802154_MIDDLE;
    default: return IEEE802154_HIGH;
    }
}

/* TX and RX share one level and a coordinator listens almost all the time,
 * so "high" there starves WiFi completely. Levels: 0 idle .. 3 high.
 * IDF default is txrx 1, txrx_at 2; ours is one step above, and the console
 * command "coex" changes it at run time (kept in NVS). */
static void radio_priority_apply(void)
{
#if CONFIG_ESP_COEX_SW_COEXIST_ENABLE
    uint8_t txrx = 2, txrx_at = 3;
    nvs_handle_t h;
    if (nvs_open("ikea", NVS_READONLY, &h) == ESP_OK) {
        nvs_get_u8(h, "coex_txrx", &txrx);
        nvs_get_u8(h, "coex_at", &txrx_at);
        nvs_close(h);
    }
    esp_ieee802154_coex_config_t cfg = {
        .idle    = IEEE802154_IDLE,
        .txrx    = prio_level(txrx),
        .txrx_at = prio_level(txrx_at),
    };
    esp_ieee802154_set_coex_config(cfg);
    ESP_LOGI(TAG, "802.15.4 coex txrx=%u txrx_at=%u", txrx, txrx_at);
#endif
}

void zb_coex_set(int txrx, int txrx_at)
{
    nvs_handle_t h;
    if (nvs_open("ikea", NVS_READWRITE, &h) == ESP_OK) {
        nvs_set_u8(h, "coex_txrx", (uint8_t)txrx);
        nvs_set_u8(h, "coex_at", (uint8_t)txrx_at);
        nvs_commit(h);
        nvs_close(h);
    }
    radio_priority_apply();
}

#define FOR_EACH_ROOM_LAMP(rm_, i)                     \\
    for (int i = 0; i < s_device_count; i++)           \\
        if (s_devices[i].type == DEV_LAMP && s_devices[i].room == (rm_))

static void target_lamp(esp_zb_zcl_basic_cmd_t *b, esp_zb_zcl_address_mode_t *mode, int i)
{
    b->src_endpoint = APP_ENDPOINT;
    b->dst_endpoint = IKEA_ENDPOINT;
    b->dst_addr_u.addr_short = s_devices[i].short_addr;
    *mode = ESP_ZB_APS_ADDR_MODE_16_ENDP_PRESENT;
}

/* ---------- group assignment (Zigbee context) ---------- */''', "helpers")

z = swap(z, '''    esp_zb_zcl_color_move_to_color_temperature_cmd_t cmd = {0};
    cmd.zcl_basic_cmd.src_endpoint = APP_ENDPOINT;
    cmd.zcl_basic_cmd.dst_addr_u.addr_short = (uint16_t)room;
    cmd.address_mode = ESP_ZB_APS_ADDR_MODE_16_GROUP_ENDP_NOT_PRESENT;
    cmd.color_temperature = (uint16_t)(1000000 / kelvin);
    cmd.transition_time = TRANSITION_DS;
    esp_zb_zcl_color_move_to_color_temperature_cmd_req(&cmd);
}''', '''    esp_zb_zcl_color_move_to_color_temperature_cmd_t cmd = {0};
    cmd.color_temperature = (uint16_t)(1000000 / kelvin);
    cmd.transition_time = TRANSITION_DS;
    FOR_EACH_ROOM_LAMP(room, i) {
        target_lamp(&cmd.zcl_basic_cmd, &cmd.address_mode, i);
        esp_zb_zcl_color_move_to_color_temperature_cmd_req(&cmd);
    }
}''', "room_temp_send")

z = swap(z, '''                esp_zb_zcl_move_to_level_cmd_t cmd = {0};
                cmd.zcl_basic_cmd.src_endpoint = APP_ENDPOINT;
                cmd.zcl_basic_cmd.dst_addr_u.addr_short = (uint16_t)r;
                cmd.address_mode = ESP_ZB_APS_ADDR_MODE_16_GROUP_ENDP_NOT_PRESENT;
                cmd.level = target;
                cmd.transition_time = 30;       /* 3 s fade */
                esp_zb_zcl_level_move_to_level_cmd_req(&cmd);   /* without On/Off: never turns lights on */''', '''                esp_zb_zcl_move_to_level_cmd_t cmd = {0};
                cmd.level = target;
                cmd.transition_time = 30;       /* 3 s fade */
                FOR_EACH_ROOM_LAMP(r, i) {
                    target_lamp(&cmd.zcl_basic_cmd, &cmd.address_mode, i);
                    esp_zb_zcl_level_move_to_level_cmd_req(&cmd);   /* without On/Off: never turns lights on */
                }''', "night")

z = swap(z, '''    cmd.on_off_cmd_id = zcl_cmd_id;
    esp_zb_lock_acquire(portMAX_DELAY);
    esp_zb_zcl_on_off_cmd_req(&cmd);
    if (zcl_cmd_id != ESP_ZB_ZCL_CMD_ON_OFF_TOGGLE_ID) {''', '''    cmd.on_off_cmd_id = zcl_cmd_id;
    esp_zb_lock_acquire(portMAX_DELAY);
    if (room == 0) {
        esp_zb_zcl_on_off_cmd_req(&cmd);
    } else {
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&cmd.zcl_basic_cmd, &cmd.address_mode, i);
            esp_zb_zcl_on_off_cmd_req(&cmd);
        }
    }
    if (zcl_cmd_id != ESP_ZB_ZCL_CMD_ON_OFF_TOGGLE_ID) {''', "zb_onoff")

z = swap(z, '''    cmd.transition_time = TRANSITION_DS;
    esp_zb_lock_acquire(portMAX_DELAY);
    esp_zb_zcl_level_move_to_level_with_onoff_cmd_req(&cmd);''', '''    cmd.transition_time = TRANSITION_DS;
    esp_zb_lock_acquire(portMAX_DELAY);
    if (room == 0) {
        esp_zb_zcl_level_move_to_level_with_onoff_cmd_req(&cmd);
    } else {
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&cmd.zcl_basic_cmd, &cmd.address_mode, i);
            esp_zb_zcl_level_move_to_level_with_onoff_cmd_req(&cmd);
        }
    }''', "zb_level")

z = swap(z, '''    cmd.transition_time = TRANSITION_DS;
    esp_zb_lock_acquire(portMAX_DELAY);
    esp_zb_zcl_color_move_to_color_temperature_cmd_req(&cmd);
    room_pending_set(room, -1, -1, cmd.color_temperature);''', '''    cmd.transition_time = TRANSITION_DS;
    esp_zb_lock_acquire(portMAX_DELAY);
    if (room == 0) {
        esp_zb_zcl_color_move_to_color_temperature_cmd_req(&cmd);
    } else {
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&cmd.zcl_basic_cmd, &cmd.address_mode, i);
            esp_zb_zcl_color_move_to_color_temperature_cmd_req(&cmd);
        }
    }
    room_pending_set(room, -1, -1, cmd.color_temperature);''', "zb_temp")

z = swap(z, '''        } else {
            int sent = 0;
            for (int i = 0; i < s_device_count && i < 64; i++) {''', '''        } else {
            remote_unbind_group(dev, room);   /* group frames get lost, see radio_priority_apply() */
            int sent = 0;
            for (int i = 0; i < s_device_count && i < 64; i++) {''', "unbind")

z = swap(z, '''    s_rb_arrows_ok = false;
    s_rb_per_lamp = false;
    s_rb_lamp_mask = 0;''', '''    s_rb_arrows_ok = false;
    s_rb_per_lamp = true;    /* bind straight to the lamps: acknowledged unicast instead of a group broadcast */
    s_rb_lamp_mask = 0;''', "per_lamp")

z = swap(z, '''        } else {
            s_zb_ready = true;
            event_log("Zigbee agi hazir (kanal %d)", esp_zb_get_current_channel());''', '''        } else {
            s_zb_ready = true;
            radio_priority_apply();
            event_log("Zigbee agi hazir (kanal %d)", esp_zb_get_current_channel());''', "ready")

z = swap(z, '''        if (err == ESP_OK) {
            s_zb_ready = true;
            event_log("Yeni Zigbee agi kuruldu (kanal %d)", esp_zb_get_current_channel());''', '''        if (err == ESP_OK) {
            s_zb_ready = true;
            radio_priority_apply();
            event_log("Yeni Zigbee agi kuruldu (kanal %d)", esp_zb_get_current_channel());''', "formed")

open(Z, "w", encoding="utf-8", newline="\n").write(z)

K = "main/console.c"
k = open(K, encoding="utf-8").read()

k = swap(k, '''static int cmd_netreset(int argc, char **argv)''', '''void zb_coex_set(int txrx, int txrx_at);

static int cmd_coex(int argc, char **argv)
{
    if (argc < 3) {
        printf("coex <txrx 0-3> <txrx_at 0-3>  (0 idle, 1 low, 2 middle, 3 high; IDF default 1 2)\\n");
        return 1;
    }
    zb_coex_set(atoi(argv[1]), atoi(argv[2]));
    printf("ok\\n");
    return 0;
}

static int cmd_netreset(int argc, char **argv)''', "cmd_coex")

k = swap(k, '''        { .command = "netreset",''', '''        { .command = "coex",     .help = "coex <txrx 0-3> <txrx_at 0-3>",          .func = cmd_coex },
        { .command = "netreset",''', "register")

open(K, "w", encoding="utf-8", newline="\n").write(k)

c = open(C, encoding="utf-8").read()
c = swap(c, "esp_http_server esp_timer json lwip", "esp_http_server esp_timer json lwip ieee802154", "cmake")
open(C, "w", encoding="utf-8", newline="\n").write(c)

print("fix applied")

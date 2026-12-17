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

/* Off: a lamp that also hears the remote acts twice (explicit repeat, then its
 * own toggle) and ends where it started. Lamps act on the remote themselves. */
static bool s_relay_enabled = false;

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

/* What the remote holds after binding, and which firmware it runs: IKEA
 * remotes bind differently per firmware (one group only, or devices only). */
static void bind_table_cb(const esp_zb_zdo_binding_table_info_t *t, void *user_ctx)
{
    event_log("DIAG bindningar: status 0x%02x, %u st", t->status, t->total);
    for (const esp_zb_zdo_binding_table_record_t *r = t->record; r; r = r->next) {
        if (r->dst_addr_mode == ESP_ZB_ZDO_BIND_DST_ADDR_MODE_16_BIT_GROUP) {
            event_log("DIAG  kluster 0x%04x -> grupp %u", r->cluster_id, r->dst_address.addr_short);
        } else {
            event_log("DIAG  kluster 0x%04x -> enhet ..%02x%02x ep %u", r->cluster_id,
                      r->dst_address.addr_long[1], r->dst_address.addr_long[0], r->dst_endp);
        }
    }
}

static void remote_inspect_cb(uint8_t idx)
{
    if (idx >= s_device_count) {
        return;
    }
    const device_t *dev = &s_devices[idx];
    esp_zb_zdo_mgmt_bind_param_t req = { .start_index = 0, .dst_addr = dev->short_addr };
    esp_zb_zdo_binding_table_req(&req, bind_table_cb, NULL);
    static uint16_t attrs[] = { 0x4000, 0x0006, 0x0005 };   /* SW build, date code, model */
    esp_zb_zcl_read_attr_cmd_t rd = {0};
    rd.zcl_basic_cmd.src_endpoint = APP_ENDPOINT;
    rd.zcl_basic_cmd.dst_endpoint = IKEA_ENDPOINT;
    rd.zcl_basic_cmd.dst_addr_u.addr_short = dev->short_addr;
    rd.address_mode = ESP_ZB_APS_ADDR_MODE_16_ENDP_PRESENT;
    rd.clusterID = ESP_ZB_ZCL_CLUSTER_ID_BASIC;
    rd.attr_number = 3;
    rd.attr_field = attrs;
    esp_zb_zcl_read_attr_cmd_req(&rd);
}

/* A device binding next to the group binding leaves IKEA remotes silent. */
static void remote_unbind_me(const device_t *dev)
{
    static const uint16_t clusters[] = { ESP_ZB_ZCL_CLUSTER_ID_ON_OFF, ESP_ZB_ZCL_CLUSTER_ID_LEVEL_CONTROL,
                                         ESP_ZB_ZCL_CLUSTER_ID_SCENES };
    for (size_t i = 0; i < sizeof(clusters) / sizeof(clusters[0]); i++) {
        esp_zb_zdo_bind_req_param_t req = {0};
        memcpy(req.src_address, dev->ieee, sizeof(esp_zb_ieee_addr_t));
        req.src_endp = IKEA_ENDPOINT;
        req.cluster_id = clusters[i];
        req.dst_addr_mode = ESP_ZB_ZDO_BIND_DST_ADDR_MODE_64_BIT_EXTENDED;
        esp_zb_get_long_address(req.dst_address_u.addr_long);
        req.dst_endp = APP_ENDPOINT;
        req.req_dst_addr = dev->short_addr;
        esp_zb_zdo_device_unbind_req(&req, NULL, NULL);
    }
}

'''

# Radio-level view: what a remote really transmits, even if the stack drops it.
SNIFF = r'''/* ---------- what the radio hears from the remotes ----------
 * Every 802.15.4 frame the radio driver passes up goes through here first
 * (linker --wrap, interrupt context). Frames from remotes (by MAC or NWK
 * source) and from 64-bit sources such as joining devices are copied to a
 * ring and printed by a small task: a button press shows up here even if the
 * Zigbee stack drops it before the APS layer. */
#define SNIFF_SLOTS 16
#define SNIFF_LEN   80
typedef struct {
    uint8_t len;                 /* bytes copied, from the MAC header on */
    uint8_t phr;                 /* frame length from the radio (last 2 bytes: RSSI, LQI) */
    int8_t  rssi;
    uint8_t lqi;
    uint8_t b[SNIFF_LEN];
} sniff_t;
static sniff_t s_sniff[SNIFF_SLOTS];
static volatile uint32_t s_sniff_head, s_sniff_tail, s_sniff_lost;
static volatile uint16_t s_sniff_watch[4];

void __real_ieee802154_inner_receive_done(uint8_t *data, esp_ieee802154_frame_info_t *frame_info);
void __wrap_ieee802154_inner_receive_done(uint8_t *data, esp_ieee802154_frame_info_t *frame_info);

void IRAM_ATTR __wrap_ieee802154_inner_receive_done(uint8_t *data, esp_ieee802154_frame_info_t *frame_info)
{
    uint8_t n = data[0] & 0x7f;
    const uint8_t *m = data + 1;
    if (n >= 5) {
        uint16_t fc = m[0] | (m[1] << 8);
        int dmode = (fc >> 10) & 3, smode = (fc >> 14) & 3;
        int q = 3;
        if (dmode) {
            q += 2 + (dmode == 3 ? 8 : 2);
        }
        bool keep = false;
        uint16_t src = 0;
        if (smode) {
            if (!(fc & 0x40)) {
                q += 2;
            }
            if (smode == 2 && q + 2 <= n) {
                src = m[q] | (m[q + 1] << 8);
            }
            q += smode == 3 ? 8 : 2;
            keep = smode == 3;
        }
        uint16_t nsrc = ((fc & 7) == 1 && q + 6 <= n) ? (uint16_t)(m[q + 4] | (m[q + 5] << 8)) : 0;
        for (int i = 0; i < 4; i++) {
            uint16_t w = s_sniff_watch[i];
            if (w && (w == src || w == nsrc)) {
                keep = true;
            }
        }
        uint32_t h = s_sniff_head;
        if (keep && h - s_sniff_tail >= SNIFF_SLOTS) {
            s_sniff_lost++;
        } else if (keep) {
            sniff_t *e = &s_sniff[h % SNIFF_SLOTS];
            uint8_t c = n > SNIFF_LEN ? SNIFF_LEN : n;
            for (int i = 0; i < c; i++) {
                e->b[i] = m[i];
            }
            e->len = c;
            e->phr = n;
            e->rssi = frame_info->rssi;
            e->lqi = frame_info->lqi;
            __asm__ __volatile__("" ::: "memory");
            s_sniff_head = h + 1;
        }
    }
    __real_ieee802154_inner_receive_done(data, frame_info);
}

/* The network key, to read what a remote sends (NWK frames are encrypted). */
static uint8_t s_nwk_key[16];
static volatile bool s_nwk_key_ok;

static void sniff_key_load(void)          /* Zigbee task */
{
    s_nwk_key_ok = esp_zb_secur_primary_network_key_get(s_nwk_key) == ESP_OK;
}

/* Decrypt a secured NWK data frame (security level 5: AES-CCM, 4-byte MIC).
 * Returns the length of the APS frame written to out, or -1. */
static int nwk_decrypt(const uint8_t *nwk, int len, uint8_t *out, int out_size)
{
    if (!s_nwk_key_ok || len < 8) {
        return -1;
    }
    unsigned nfc = nwk[0] | (nwk[1] << 8);
    if (!((nfc >> 9) & 1)) {
        return -1;
    }
    int r = 8 + ((nfc >> 11) & 1) * 8 + ((nfc >> 12) & 1) * 8 + ((nfc >> 8) & 1);
    if ((nfc >> 10) & 1) {                    /* source route subframe */
        if (r >= len) {
            return -1;
        }
        r += 2 + 2 * nwk[r];
    }
    if (r + 5 > len) {
        return -1;
    }
    uint8_t sc = nwk[r];
    int ext = (sc >> 5) & 1, keyid = (sc >> 3) & 3;
    int aux = 5 + (ext ? 8 : 0) + (keyid == 1 ? 1 : 0);
    int plen = len - (r + aux) - 4;
    uint8_t ad[64];
    if (!ext || plen <= 0 || plen > out_size || r + aux > (int)sizeof(ad)) {
        return -1;
    }
    memcpy(ad, nwk, r + aux);
    ad[r] = (uint8_t)((sc & ~0x07) | 0x05);
    uint8_t nonce[13];
    memcpy(nonce, nwk + r + 5, 8);            /* source IEEE address */
    memcpy(nonce + 8, nwk + r + 1, 4);        /* frame counter */
    nonce[12] = ad[r];
    for (int attempt = 0; attempt < 2; attempt++) {
        uint8_t key[16];
        for (int i = 0; i < 16; i++) {
            key[i] = attempt ? s_nwk_key[15 - i] : s_nwk_key[i];
        }
        mbedtls_ccm_context ctx;
        mbedtls_ccm_init(&ctx);
        int rc = mbedtls_ccm_setkey(&ctx, MBEDTLS_CIPHER_ID_AES, key, 128);
        if (rc == 0) {
            rc = mbedtls_ccm_auth_decrypt(&ctx, plen, nonce, 13, ad, r + aux, nwk + r + aux, out, nwk + len - 4, 4);
        }
        mbedtls_ccm_free(&ctx);
        memset(key, 0, sizeof(key));
        if (rc == 0) {
            return plen;
        }
    }
    return -1;
}

/* IKEA remotes on firmware 2.3.014 send every button to group 0, whatever they
 * are bound to, so a lamp cannot tell the remotes apart. The board reads each
 * press and repeats it by unicast to the lamps of the room the remote controls;
 * the lamps are kept out of group 0 (lamps_leave_group0). Zigbee lock held. */
static int remote_forward(int room, uint16_t cl, const uint8_t *zcl, int zlen)
{
    if (zlen < 3 || (zcl[0] & 0x03) != 0x01) {
        return 0;
    }
    int hdr = (zcl[0] & 0x04) ? 5 : 3;        /* manufacturer code present */
    if (zlen < hdr) {
        return 0;
    }
    uint8_t cmd = zcl[hdr - 1];
    const uint8_t *pl = zcl + hdr;
    int n = zlen - hdr, sent = 0;
    if (cl == ESP_ZB_ZCL_CLUSTER_ID_ON_OFF) {
        uint8_t id = cmd == 0x40 ? 0x00 : (cmd == 0x41 || cmd == 0x42) ? 0x01 : cmd;
        if (id > 0x02) {
            return 0;
        }
        esp_zb_zcl_on_off_cmd_t c = {0};
        c.on_off_cmd_id = id;
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
            esp_zb_zcl_on_off_cmd_req(&c);
            sent++;
        }
    } else if (cl != ESP_ZB_ZCL_CLUSTER_ID_LEVEL_CONTROL) {
        return 0;
    } else if ((cmd == 0x02 || cmd == 0x06) && n >= 4) {          /* step: dim button clicked */
        esp_zb_zcl_level_step_cmd_t c = {0};
        c.step_mode = pl[0];
        c.step_size = pl[1];
        c.transition_time = (uint16_t)(pl[2] | (pl[3] << 8));
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
            if (cmd == 0x06) {
                esp_zb_zcl_level_step_with_onoff_cmd_req(&c);
            } else {
                esp_zb_zcl_level_step_cmd_req(&c);
            }
            sent++;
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
            sent++;
        }
    } else if (cmd == 0x03 || cmd == 0x07) {                      /* stop: dim button released */
        esp_zb_zcl_level_stop_cmd_t c = {0};
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
            esp_zb_zcl_level_stop_cmd_req(&c);
            sent++;
        }
    } else if ((cmd == 0x00 || cmd == 0x04) && n >= 3) {          /* move to level */
        esp_zb_zcl_move_to_level_cmd_t c = {0};
        c.level = pl[0];
        c.transition_time = (uint16_t)(pl[1] | (pl[2] << 8));
        FOR_EACH_ROOM_LAMP(room, i) {
            target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
            if (cmd == 0x04) {
                esp_zb_zcl_level_move_to_level_with_onoff_cmd_req(&c);
            } else {
                esp_zb_zcl_level_move_to_level_cmd_req(&c);
            }
            sent++;
        }
    }
    return sent;
}

/* One remote for every light: the arrows pick the room a remote controls
 * (its own room until an arrow is pressed), and the chosen lamps blink. */
static struct { uint16_t remote; uint8_t room; } s_remote_sel[4];

static int remote_target(uint16_t remote, int home)
{
    for (int i = 0; i < 4; i++) {
        if (s_remote_sel[i].remote == remote && s_remote_sel[i].room) {
            return s_remote_sel[i].room;
        }
    }
    return home;
}

static void remote_target_set(uint16_t remote, int room)
{
    int slot = -1;
    for (int i = 0; i < 4 && slot < 0; i++) {
        if (s_remote_sel[i].remote == remote) {
            slot = i;
        }
    }
    for (int i = 0; i < 4 && slot < 0; i++) {
        if (!s_remote_sel[i].remote) {
            slot = i;
        }
    }
    if (slot < 0) {
        slot = 0;
    }
    s_remote_sel[slot].remote = remote;
    s_remote_sel[slot].room = (uint8_t)room;
}

static bool room_has_lamp(int room)
{
    FOR_EACH_ROOM_LAMP(room, i) {
        return true;
    }
    return false;
}

static int room_next(int room, int dir)
{
    for (int k = 1; k <= MAX_ROOM; k++) {
        int r = ((room - 1 + dir * k) % MAX_ROOM + MAX_ROOM) % MAX_ROOM + 1;
        if (room_has_lamp(r)) {
            return r;
        }
    }
    return room;
}

/* Zigbee lock held or Zigbee task. */
static void room_blink(int room)
{
    FOR_EACH_ROOM_LAMP(room, i) {
        esp_zb_zcl_identify_trigger_effect_cmd_t c = {0};
        target_lamp(&c.zcl_basic_cmd, &c.address_mode, i);
        c.effect_id = 0x00;                       /* blink: on/off once */
        c.effect_variant = 0x00;
        esp_zb_zcl_identify_trigger_effect_cmd_req(&c);
    }
}

/* Zigbee task: a lamp without the blink effect identifies (blinks) for 2 s instead. */
static void lamp_identify(uint16_t addr)
{
    esp_zb_zcl_identify_cmd_t c = {0};
    c.zcl_basic_cmd.src_endpoint = APP_ENDPOINT;
    c.zcl_basic_cmd.dst_endpoint = IKEA_ENDPOINT;
    c.zcl_basic_cmd.dst_addr_u.addr_short = addr;
    c.address_mode = ESP_ZB_APS_ADDR_MODE_16_ENDP_PRESENT;
    c.identify_time = 2;
    esp_zb_zcl_identify_cmd_req(&c);
}

static void remote_press(uint16_t remote, uint16_t group, uint16_t cl, const uint8_t *zcl, int zlen)
{
    int hdr = (zlen >= 1 && (zcl[0] & 0x04)) ? 5 : 3;     /* manufacturer code present */
    if (zlen < hdr || (zcl[0] & 0x03) != 0x01) {
        return;
    }
    uint8_t cmd = zcl[hdr - 1];
    unsigned arrow = zlen >= hdr + 2 ? (unsigned)(zcl[hdr] | (zcl[hdr + 1] << 8)) : 0;
    char label[ROOM_NAME_LEN + 8];
    esp_zb_lock_acquire(portMAX_DELAY);
    int idx = -1;
    for (int i = 0; i < s_device_count; i++) {
        if (s_devices[i].type == DEV_REMOTE && s_devices[i].short_addr == remote) {
            idx = i;
        }
    }
    int room = remote_target(remote, idx >= 0 ? s_devices[idx].room : 0), sent = 0;
    int what = 0;                                 /* 0 nothing, 1 forwarded, 2 new lamp, 3 lamps act themselves */
    if (room < 1 || room > MAX_ROOM) {
        what = 0;
    } else if (cl == ESP_ZB_ZCL_CLUSTER_ID_SCENES) {
        /* IKEA arrows: 0x07 click, 0x08 hold; value 0x0101/0x0D01 left, 0x0100/0x0D00 right
         * (value 2 comes with holding the middle button) */
        if ((cmd == 0x07 || cmd == 0x08) && (arrow == 0x0100 || arrow == 0x0101 || arrow == 0x0D00 || arrow == 0x0D01)) {
            room = room_next(room, (arrow & 1) ? -1 : 1);
            remote_target_set(remote, room);
            room_blink(room);
            what = 2;
        }
    } else if (group >= 1 && group <= MAX_ROOM && room_has_lamp(group)) {
        what = 3;                                 /* sent to a lamp group: those lamps act themselves */
    } else {
        sent = remote_forward(room, cl, zcl, zlen);
        what = sent ? 1 : 0;
    }
    room_label(room, label, sizeof(label));
    esp_zb_lock_release();
    if (what == 2) {
        event_log("Fjarrkontroll #%d styr nu: %s", idx, label);
    } else if (what == 3) {
        event_log("Fjarrkontroll #%d sander till grupp %u: lamporna i den gruppen reagerar sjalva", idx, group);
    } else {
        event_log("Fjarrkontroll #%d -> %s: kluster 0x%04x kmd 0x%02x, %d lampor", idx, label, cl, cmd, sent);
    }
}

/* One press reaches the board up to three times (from the remote and relayed by each lamp). */
static bool sniff_new_seq(uint16_t src, uint8_t seq)
{
    static struct { uint16_t src; uint8_t seq[4]; uint8_t pos; } seen[4];
    int slot = -1, empty = -1;
    for (int i = 0; i < 4; i++) {
        if (seen[i].src == src) {
            slot = i;
        } else if (!seen[i].src && empty < 0) {
            empty = i;
        }
    }
    if (slot < 0) {
        slot = empty >= 0 ? empty : 0;
        seen[slot].src = src;
        for (int k = 0; k < 4; k++) {
            seen[slot].seq[k] = seq;
        }
        seen[slot].pos = 1;
        return true;
    }
    for (int k = 0; k < 4; k++) {
        if (seen[slot].seq[k] == seq) {
            return false;
        }
    }
    seen[slot].seq[seen[slot].pos++ % 4] = seq;
    return true;
}

/* Zigbee task, once after start: a lamp in group 0 would follow every remote. */
static void lamps_leave_group0(uint8_t unused)
{
    int n = 0;
    for (int i = 0; i < s_device_count; i++) {
        if (s_devices[i].type == DEV_LAMP) {
            lamp_remove_from_group(&s_devices[i], 0);
            n++;
        }
    }
    event_log("%d lampor tas ur grupp 0 (fjarrkontrollernas gemensamma grupp); svar 'grup 0' = borttagen, 0x8b = var inte med", n);
}

static void sniff_aps(const uint8_t *nwk, int len, uint16_t remote)
{
    uint8_t aps[96];
    int alen = nwk_decrypt(nwk, len, aps, sizeof(aps));
    if (alen < 0) {
        ESP_LOGW(TAG, "RADIO-APS: kunde inte dekrypteras");
        return;
    }
    if (alen < 8 || (aps[0] & 3) != 0) {
        ESP_LOGI(TAG, "RADIO-APS: ramtyp %d, %d byte", aps[0] & 3, alen);
        return;
    }
    int mode = (aps[0] >> 2) & 3, p = mode == 3 ? 3 : 2;
    unsigned dst = mode == 3 ? (unsigned)(aps[1] | (aps[2] << 8)) : aps[1];
    if (p + 6 > alen) {
        return;
    }
    unsigned cl = aps[p] | (aps[p + 1] << 8), prof = aps[p + 2] | (aps[p + 3] << 8);
    unsigned sep = aps[p + 4], nr = aps[p + 5];
    p += 6;
    char hx[3 * 12 + 1] = "";
    for (int i = p, k = 0; i < alen && k < 12; i++, k++) {
        snprintf(hx + 3 * k, 4, "%02x ", aps[i]);
    }
    event_log("RADIO-APS 0x%04hx %s %u kl 0x%04x prof 0x%04x ep %u nr %u: %s", remote,
              mode == 3 ? "-> grupp" : mode == 2 ? "-> broadcast ep" : "-> ep", dst, cl, prof, sep, nr, hx);
    /* on/off and dimming only from group frames (an APS broadcast already reaches
     * every lamp); the arrows from any frame, lamps ignore them */
    if (prof == 0x0104 && ((mode == 3 && (cl == 0x0006 || cl == 0x0008)) || cl == 0x0005)) {
        remote_press(remote, mode == 3 ? (uint16_t)dst : 0xffff, (uint16_t)cl, aps + p, alen - p);
    }
}

static void sniff_print(const sniff_t *e)
{
    const uint8_t *m = e->b;
    int n = e->len;
    int lim = e->phr - 2 < n ? e->phr - 2 : n;
    uint16_t fc = m[0] | (m[1] << 8);
    int type = fc & 7, dmode = (fc >> 10) & 3, smode = (fc >> 14) & 3;
    unsigned mdst = 0xffff, msrc = 0xffff;
    int q = 3;
    if (dmode) {
        q += 2;
        if (dmode == 2 && q + 2 <= n) {
            mdst = m[q] | (m[q + 1] << 8);
        }
        q += dmode == 3 ? 8 : 2;
    }
    if (smode) {
        if (!(fc & 0x40)) {
            q += 2;
        }
        if (smode == 2 && q + 2 <= n) {
            msrc = m[q] | (m[q + 1] << 8);
        }
        q += smode == 3 ? 8 : 2;
    }
    char what[100] = "";
    bool decrypt = false;
    unsigned nsrc = 0;
    if (type == 3 && q < lim) {
        if (m[q] == 0x04) {
            return;                               /* data request (poll): every second after a press */
        }
        snprintf(what, sizeof(what), "mac-kmd 0x%02x", m[q]);
    } else if (type == 1 && q + 8 <= lim) {
        unsigned nfc = m[q] | (m[q + 1] << 8);
        nsrc = m[q + 4] | (m[q + 5] << 8);
        int r = q + 8 + ((nfc >> 11) & 1) * 8 + ((nfc >> 12) & 1) * 8 + ((nfc >> 8) & 1);
        unsigned long ctr = 0;
        if (((nfc >> 9) & 1) && r + 5 <= n) {
            ctr = m[r + 1] | (m[r + 2] << 8) | ((unsigned long)m[r + 3] << 16) | ((unsigned long)m[r + 4] << 24);
        }
        snprintf(what, sizeof(what), "nwk %s 0x%04x -> 0x%04x radie %u seq %u mc %u fk %lu, %d byte",
                 (nfc & 3) == 0 ? "data" : "kmd", nsrc, (unsigned)(m[q + 2] | (m[q + 3] << 8)), m[q + 6], m[q + 7],
                 (nfc >> 8) & 1, ctr, lim - q);
        bool from_remote = false;
        for (int i = 0; i < 4; i++) {
            if (s_sniff_watch[i] && s_sniff_watch[i] == nsrc) {
                from_remote = true;
            }
        }
        decrypt = (nfc & 3) == 0 && from_remote && sniff_new_seq((uint16_t)nsrc, m[q + 7]);
    } else {
        snprintf(what, sizeof(what), "typ %d", type);
    }
    ESP_LOGI(TAG, "RADIO %s0x%04x -> 0x%04x mac-seq %u rssi %d lqi %u ack %d: %s", smode == 3 ? "ext " : "", msrc,
             mdst, m[2], e->rssi, e->lqi, (fc >> 5) & 1, what);
    if (decrypt) {
        sniff_aps(m + q, lim - q, (uint16_t)nsrc);
    }
}

static void sniff_task(void *arg)
{
    uint32_t lost = 0;
    for (;;) {
        uint16_t watch[4] = { 0 };
        int w = 0;
        for (int i = 0; i < s_device_count && w < 4; i++) {
            if (s_devices[i].type == DEV_REMOTE) {
                watch[w++] = s_devices[i].short_addr;
            }
        }
        for (int i = 0; i < 4; i++) {
            s_sniff_watch[i] = watch[i];
        }
        while (s_sniff_tail != s_sniff_head) {
            sniff_print(&s_sniff[s_sniff_tail % SNIFF_SLOTS]);
            s_sniff_tail = s_sniff_tail + 1;
        }
        if (s_sniff_lost != lost) {
            lost = s_sniff_lost;
            ESP_LOGW(TAG, "RADIO %lu ramar tappade i loggen", (unsigned long)lost);
        }
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

static void sniff_start(void)
{
    static bool started;
    if (!started) {
        started = true;
        xTaskCreate(sniff_task, "sniff", 6144, NULL, 2, NULL);
    }
}

'''
z = swap(z, '''#include "aps/esp_zigbee_aps.h"''', '''#include "aps/esp_zigbee_aps.h"
#include "nwk/esp_zigbee_nwk.h"
#include "esp_attr.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/ccm.h"''', "nwk_include")
z = swap(z, '''static void remote_unbind_group(const device_t *dev, uint8_t room)
{''', RELAY + SNIFF + '''static void remote_unbind_group(const device_t *dev, uint8_t room)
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
        event_log("DIAG aps 0x%04hx p%04x -> %s0x%04hx m%u ep%u s%u kl 0x%04x lqi %d: %.24s", ind.src_short_addr,
                  ind.profile_id, ind.dst_addr_mode == 0x01 ? "grupp " : "", ind.dst_short_addr, ind.dst_addr_mode,
                  ind.dst_endpoint, ind.security_status, ind.cluster_id, ind.lqi, hex);
    }
    if (s_relay_enabled && src >= 0 && s_devices[src].type == DEV_REMOTE && ind.status == 0 && ind.profile_id != 0
        && remote_relay(&ind, s_devices[src].room)) {
        return true;
    }''', "aps_log_relay")
z = swap(z, '''    s_rb_per_lamp = false;   /* IKEA remotes send to their room's group */''',
         '''    s_rb_per_lamp = false;   /* IKEA remotes send to their room's group */
    own_group_join(s_devices[idx].room);''', "own_group_on_bind")
z = swap(z, '''            radio_priority_apply();
            event_log("Zigbee agi hazir (kanal %d)", esp_zb_get_current_channel());''', '''            radio_priority_apply();
            own_groups_join();
            sniff_key_load();
            sniff_start();
            esp_zb_scheduler_alarm((esp_zb_callback_t)lamps_leave_group0, 0, 8000);
            esp_zb_scheduler_alarm((esp_zb_callback_t)lamps_leave_group0, 0, 30000);
            esp_zb_scheduler_alarm((esp_zb_callback_t)nbr_dump_cb, 0, 60000);
            event_log("Zigbee agi hazir (kanal %d)", esp_zb_get_current_channel());''', "own_groups_boot")

# IKEA remotes bind to one group only: the arrows go to the room's group as
# well (the board hears them there) instead of a device binding to the board.
z = swap(z, '''    if (!s_rb_arrows_ok) {
        esp_zb_ieee_addr_t me;
        esp_zb_get_long_address(me);
        bind_req(dev, ESP_ZB_ZCL_CLUSTER_ID_SCENES, APP_ENDPOINT, me, arrows_bind_cb, 0);
    }''', '''    if (!s_rb_arrows_ok) {
        bind_req(dev, ESP_ZB_ZCL_CLUSTER_ID_SCENES, room, NULL, arrows_bind_cb, 0);
    }''', "arrows_to_group")
z = swap(z, '''        event_log("Kumanda #%d hazir", s_rb_idx);
        s_rb_idx = -1;''', '''        event_log("Kumanda #%d hazir", s_rb_idx);
        remote_unbind_me(&s_devices[s_rb_idx]);
        esp_zb_scheduler_alarm((esp_zb_callback_t)remote_inspect_cb, (uint8_t)s_rb_idx, 1500);
        s_rb_idx = -1;''', "inspect_when_ready")
z = swap(z, '''        for (esp_zb_zcl_read_attr_resp_variable_t *v = m->variables; v; v = v->next) {
            if (v->status == ESP_ZB_ZCL_STATUS_SUCCESS) {''', '''        for (esp_zb_zcl_read_attr_resp_variable_t *v = m->variables; v; v = v->next) {
            if (v->status == ESP_ZB_ZCL_STATUS_SUCCESS && m->info.cluster == ESP_ZB_ZCL_CLUSTER_ID_BASIC
                && v->attribute.data.value && v->attribute.data.type == ESP_ZB_ZCL_ATTR_TYPE_CHAR_STRING) {
                const uint8_t *sv = v->attribute.data.value;
                event_log("DIAG 0x%04hx attr 0x%04x: %.*s", m->info.src_address.u.short_addr, v->attribute.id,
                          sv[0] > 40 ? 40 : sv[0], (const char *)sv + 1);
            }
            if (v->status == ESP_ZB_ZCL_STATUS_SUCCESS) {''', "basic_attr_log")

# Arrows: the remote's room, whatever group the remote sends to.
z = swap(z, '''    int room = 0;
    if (ind.dst_addr_mode == 0x01) {          /* group frame: the group is the room */
        room = ind.dst_short_addr;
    } else {                                  /* bound to this board: the remote's room */
        for (int i = 0; i < s_device_count; i++) {
            if (s_devices[i].short_addr == ind.src_short_addr) {
                room = s_devices[i].room;
            }
        }
    }''', '''    int room = 0;
    for (int i = 0; i < s_device_count; i++) {   /* the remote's room, whatever group it sends to */
        if (s_devices[i].short_addr == ind.src_short_addr) {
            room = s_devices[i].room;
        }
    }''', "arrows_room")

# The arrows pick the lamp now (remote_press); the board's own arrow handling
# (colour temperature) would act on the same press.
z = swap(z, '''    if (ind.status != 0 || ind.cluster_id != ESP_ZB_ZCL_CLUSTER_ID_SCENES || ind.asdu_length < 3) {
        return false;
    }''', '''    if (src >= 0 && s_devices[src].type == DEV_REMOTE && ind.cluster_id == ESP_ZB_ZCL_CLUSTER_ID_SCENES) {
        return true;                          /* arrows choose the lamp (remote_press) */
    }
    if (ind.status != 0 || ind.cluster_id != ESP_ZB_ZCL_CLUSTER_ID_SCENES || ind.asdu_length < 3) {
        return false;
    }''', "arrows_choose_lamp")

# A lamp that rejects the blink effect identifies instead.
z = swap(z, '''            event_log("Cihaz 0x%04hx komutu reddetti: kume 0x%04x komut 0x%02x durum 0x%02x",
                      m->info.src_address.u.short_addr, m->info.cluster, m->resp_to_cmd, m->status_code);''', '''            event_log("Cihaz 0x%04hx komutu reddetti: kume 0x%04x komut 0x%02x durum 0x%02x",
                      m->info.src_address.u.short_addr, m->info.cluster, m->resp_to_cmd, m->status_code);
            if (m->info.cluster == ESP_ZB_ZCL_CLUSTER_ID_IDENTIFY && m->resp_to_cmd == 0x40) {
                lamp_identify(m->info.src_address.u.short_addr);
            }''', "blink_fallback")

open(Z, "w", encoding="utf-8", newline="\n").write(z)

# Route the radio driver's receive callback through the sniffer above, and
# link mbedtls for reading the remote's encrypted frames.
C = "main/CMakeLists.txt"
c = open(C, encoding="utf-8").read()
c = swap(c, "json lwip ieee802154", "json lwip ieee802154 mbedtls", "cmake_mbedtls")
if "--wrap=ieee802154_inner_receive_done" not in c:
    c += '\ntarget_link_libraries(${COMPONENT_LIB} INTERFACE "-Wl,--wrap=ieee802154_inner_receive_done")\n'
open(C, "w", encoding="utf-8", newline="\n").write(c)
print("diagnostics applied")

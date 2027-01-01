/*
 * Remmina protocol plugin for the custom Linux RDP ("RDP\x03") wire protocol.
 */

#include <arpa/inet.h>
#include <errno.h>
#include <gdk/gdk.h>
#include <gtk/gtk.h>
#include <netdb.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include <zlib.h>

#include <remmina/plugin.h>

#define LINUXRDP_MAGIC_0 'R'
#define LINUXRDP_MAGIC_1 'D'
#define LINUXRDP_MAGIC_2 'T'
#define LINUXRDP_VERSION 3

enum {
    FRAME_AUTH_REQUEST  = 0x01,
    FRAME_AUTH_RESPONSE = 0x02,
    FRAME_AUTH_OK       = 0x03,
    FRAME_AUTH_FAIL     = 0x04,
    FRAME_SCREEN_FRAME  = 0x05,
    FRAME_MOUSE_MOVE    = 0x06,
    FRAME_MOUSE_CLICK   = 0x07,
    FRAME_KEY_DOWN      = 0x08,
    FRAME_KEY_UP        = 0x09,
    FRAME_PING          = 0x0C,
    FRAME_PONG          = 0x0D,
    FRAME_CLIPBOARD_SET = 0x0E,
    FRAME_CLIPBOARD_REQ = 0x0F
};

typedef struct {
    GtkWidget *drawing_area;
    int sock;
    pthread_t thread;
    gboolean running;

    GMutex frame_mutex;
    GdkPixbuf *pixbuf;
    uint8_t *rgb_fb;
    int remote_w;
    int remote_h;
} LinuxRdpData;

static RemminaPluginService *remmina_plugin_service = NULL;

static uint16_t read_u16_le(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static uint32_t read_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void write_u16_le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFF);
    p[1] = (uint8_t)((v >> 8) & 0xFF);
}

static void write_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF);
    p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF);
    p[3] = (uint8_t)((v >> 24) & 0xFF);
}

static int send_all(int sock, const uint8_t *buf, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = send(sock, buf + sent, len - sent, 0);
        if (n <= 0) return -1;
        sent += (size_t)n;
    }
    return 0;
}

static int recv_exact(int sock, uint8_t *buf, size_t len) {
    size_t got = 0;
    while (got < len) {
        ssize_t n = recv(sock, buf + got, len - got, 0);
        if (n <= 0) return -1;
        got += (size_t)n;
    }
    return 0;
}

static int send_frame(int sock, uint8_t ftype, const uint8_t *payload, uint32_t plen) {
    uint8_t hdr[10];
    hdr[0] = LINUXRDP_MAGIC_0;
    hdr[1] = LINUXRDP_MAGIC_1;
    hdr[2] = LINUXRDP_MAGIC_2;
    hdr[3] = LINUXRDP_VERSION;
    hdr[4] = LINUXRDP_VERSION;
    hdr[5] = ftype;
    write_u32_le(hdr + 6, plen);
    if (send_all(sock, hdr, sizeof(hdr)) < 0) return -1;
    if (plen > 0 && payload != NULL) {
        if (send_all(sock, payload, plen) < 0) return -1;
    }
    return 0;
}

static gboolean queue_redraw(gpointer user_data) {
    RemminaProtocolWidget *gp = (RemminaProtocolWidget *)user_data;
    LinuxRdpData *data = (LinuxRdpData *)g_object_get_data(G_OBJECT(gp), "plugin-data");
    if (data && data->drawing_area && GTK_IS_WIDGET(data->drawing_area)) {
        gtk_widget_queue_draw(data->drawing_area);
    }
    return G_SOURCE_REMOVE;
}

static int handle_screen_frame(RemminaProtocolWidget *gp, LinuxRdpData *data,
                               const uint8_t *payload, uint32_t plen) {
    const uint8_t *raw = payload;
    size_t raw_len = plen;
    uint8_t *decomp = NULL;

    /* Check zlib flag 0x02 + valid zlib header */
    if (raw_len >= 3 && raw[0] == 0x02 && (raw[1] & 0x0F) == 8 &&
        (((uint16_t)raw[1] << 8) | raw[2]) % 31 == 0) {
        uLongf out_cap = 1920 * 1080 * 3 + 4096;
        decomp = (uint8_t *)malloc(out_cap);
        if (!decomp) return -1;
        uLongf out_len = out_cap;
        int zrc = uncompress(decomp, &out_len, raw + 1, (uLong)(raw_len - 1));
        if (zrc == Z_BUF_ERROR) {
            free(decomp);
            out_cap = 3840 * 2160 * 3 + 4096;
            decomp = (uint8_t *)malloc(out_cap);
            if (!decomp) return -1;
            out_len = out_cap;
            zrc = uncompress(decomp, &out_len, raw + 1, (uLong)(raw_len - 1));
        }
        if (zrc != Z_OK) {
            free(decomp);
            return -1;
        }
        raw = decomp;
        raw_len = (size_t)out_len;
    }

    if (raw_len < 8) {
        free(decomp);
        return -1;
    }

    uint16_t w = read_u16_le(raw + 0);
    uint16_t h = read_u16_le(raw + 2);
    uint16_t num_rects = read_u16_le(raw + 6);
    size_t offset = 8 + (size_t)num_rects * 8;
    if (w == 0 || h == 0 || offset > raw_len) {
        free(decomp);
        return -1;
    }

    size_t expected_rgb = (size_t)w * (size_t)h * 3;
    g_mutex_lock(&data->frame_mutex);
    if (!data->rgb_fb || data->remote_w != w || data->remote_h != h) {
        g_free(data->rgb_fb);
        data->rgb_fb = (uint8_t *)g_malloc0(expected_rgb);
        data->remote_w = w;
        data->remote_h = h;
    }

    size_t stride = (size_t)w * 3;
    size_t src_idx = offset;
    for (uint16_t i = 0; i < num_rects; i++) {
        uint16_t rx = read_u16_le(raw + 8 + i * 8);
        uint16_t ry = read_u16_le(raw + 8 + i * 8 + 2);
        uint16_t rw = read_u16_le(raw + 8 + i * 8 + 4);
        uint16_t rh = read_u16_le(raw + 8 + i * 8 + 6);
        size_t row_len = (size_t)rw * 3;
        if (rx + rw > w || ry + rh > h || src_idx + row_len * rh > raw_len) {
            g_mutex_unlock(&data->frame_mutex);
            free(decomp);
            return -1;
        }
        for (uint16_t row = 0; row < rh; row++) {
            size_t dst_off = ((size_t)(ry + row) * stride) + (size_t)rx * 3;
            memcpy(data->rgb_fb + dst_off, raw + src_idx, row_len);
            src_idx += row_len;
        }
    }
    free(decomp);

    GdkPixbuf *pb = gdk_pixbuf_new_from_data(
        data->rgb_fb, GDK_COLORSPACE_RGB, FALSE, 8, w, h, w * 3, NULL, NULL
    );

    if (data->pixbuf) g_object_unref(data->pixbuf);
    data->pixbuf = pb;
    g_mutex_unlock(&data->frame_mutex);

    g_idle_add(queue_redraw, gp);
    return 0;
}

static gboolean apply_clipboard_text(gpointer u) {
    GtkClipboard *cb = gtk_clipboard_get(GDK_SELECTION_CLIPBOARD);
    gtk_clipboard_set_text(cb, (const gchar *)u, -1);
    g_free(u);
    return G_SOURCE_REMOVE;
}

static void *linuxrdp_main_thread(gpointer user_data) {
    RemminaProtocolWidget *gp = (RemminaProtocolWidget *)user_data;
    LinuxRdpData *data = (LinuxRdpData *)g_object_get_data(G_OBJECT(gp), "plugin-data");
    RemminaFile *remminafile = remmina_plugin_service->protocol_plugin_get_file(gp);

    const gchar *server = remmina_plugin_service->file_get_string(remminafile, "server");
    gint port = remmina_plugin_service->file_get_int(remminafile, "port", 3389);
    if (!server || !*server) {
        remmina_plugin_service->protocol_plugin_set_error(gp, "No server address specified.");
        remmina_plugin_service->protocol_plugin_signal_connection_closed(gp);
        return NULL;
    }

    char port_str[16];
    snprintf(port_str, sizeof(port_str), "%d", port);

    struct addrinfo hints = {0}, *res = NULL;
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    if (getaddrinfo(server, port_str, &hints, &res) != 0 || !res) {
        remmina_plugin_service->protocol_plugin_set_error(gp, "Failed to resolve %s:%d", server, port);
        remmina_plugin_service->protocol_plugin_signal_connection_closed(gp);
        return NULL;
    }

    int sock = -1;
    for (struct addrinfo *ai = res; ai != NULL; ai = ai->ai_next) {
        sock = socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
        if (sock < 0) continue;
        if (connect(sock, ai->ai_addr, ai->ai_addrlen) == 0) break;
        close(sock);
        sock = -1;
    }
    freeaddrinfo(res);

    if (sock < 0) {
        remmina_plugin_service->protocol_plugin_set_error(gp, "Cannot connect to %s:%d (%s)", server, port, strerror(errno));
        remmina_plugin_service->protocol_plugin_signal_connection_closed(gp);
        return NULL;
    }

    data->sock = sock;
    data->running = TRUE;

    gboolean is_console = remmina_plugin_service->file_get_int(remminafile, "console", FALSE);
    char auth_json[128];
    int n = snprintf(auth_json, sizeof(auth_json), "{\"console\":%s}", is_console ? "true" : "false");
    if (n > 0 && n < (int)sizeof(auth_json)) {
        send_frame(sock, FRAME_AUTH_RESPONSE, (const uint8_t *)auth_json, (uint32_t)n);
    }

    remmina_plugin_service->protocol_plugin_signal_connection_opened(gp);

    while (data->running) {
        uint8_t hdr[10];
        if (recv_exact(sock, hdr, sizeof(hdr)) < 0) break;
        if (hdr[0] != LINUXRDP_MAGIC_0 || hdr[1] != LINUXRDP_MAGIC_1 || hdr[2] != LINUXRDP_MAGIC_2) {
            break;
        }
        uint8_t ftype = hdr[5];
        uint32_t plen = read_u32_le(hdr + 6);
        if (plen > 64 * 1024 * 1024) break;

        uint8_t *payload = plen > 0 ? (uint8_t *)malloc(plen) : NULL;
        if (plen > 0 && (!payload || recv_exact(sock, payload, plen) < 0)) {
            free(payload);
            break;
        }

        if (ftype == FRAME_SCREEN_FRAME) {
            handle_screen_frame(gp, data, payload, plen);
        } else if (ftype == FRAME_CLIPBOARD_SET && payload && plen > 0) {
            char *txt = g_strndup((const gchar *)payload, plen);
            g_idle_add(apply_clipboard_text, txt);
        } else if (ftype == FRAME_PING) {
            const uint8_t pong[4] = {'p', 'o', 'n', 'g'};
            send_frame(sock, FRAME_PONG, pong, 4);
        }
        free(payload);
    }

    data->running = FALSE;
    close(sock);
    data->sock = -1;
    remmina_plugin_service->protocol_plugin_signal_connection_closed(gp);
    return NULL;
}

static gboolean on_draw(GtkWidget *widget, cairo_t *cr, gpointer user_data) {
    LinuxRdpData *data = (LinuxRdpData *)user_data;
    int win_w = gtk_widget_get_allocated_width(widget);
    int win_h = gtk_widget_get_allocated_height(widget);

    cairo_set_source_rgb(cr, 0.0, 0.0, 0.0);
    cairo_paint(cr);

    g_mutex_lock(&data->frame_mutex);
    if (data->pixbuf) {
        int rw = data->remote_w;
        int rh = data->remote_h;
        double sx = (double)win_w / (double)rw;
        double sy = (double)win_h / (double)rh;
        double scale = sx < sy ? sx : sy;
        if (scale > 0.0) {
            double ox = (win_w - rw * scale) / 2.0;
            double oy = (win_h - rh * scale) / 2.0;
            cairo_translate(cr, ox, oy);
            cairo_scale(cr, scale, scale);
            gdk_cairo_set_source_pixbuf(cr, data->pixbuf, 0.0, 0.0);
            cairo_paint(cr);
        }
    }
    g_mutex_unlock(&data->frame_mutex);
    return FALSE;
}

static void map_coords(GtkWidget *widget, LinuxRdpData *data, double wx, double wy, uint16_t *rx, uint16_t *ry) {
    int win_w = gtk_widget_get_allocated_width(widget);
    int win_h = gtk_widget_get_allocated_height(widget);
    int rw = data->remote_w > 0 ? data->remote_w : 1;
    int rh = data->remote_h > 0 ? data->remote_h : 1;
    double sx = (double)win_w / (double)rw;
    double sy = (double)win_h / (double)rh;
    double scale = sx < sy ? sx : sy;
    double ox = (win_w - rw * scale) / 2.0;
    double oy = (win_h - rh * scale) / 2.0;
    int x = (int)((wx - ox) / (scale > 0 ? scale : 1.0));
    int y = (int)((wy - oy) / (scale > 0 ? scale : 1.0));
    if (x < 0) x = 0;
    if (y < 0) y = 0;
    if (x >= rw) x = rw - 1;
    if (y >= rh) y = rh - 1;
    *rx = (uint16_t)x;
    *ry = (uint16_t)y;
}

static gboolean on_motion(GtkWidget *widget, GdkEventMotion *ev, gpointer user_data) {
    LinuxRdpData *data = (LinuxRdpData *)user_data;
    if (data->sock < 0) return FALSE;
    uint16_t rx, ry;
    map_coords(widget, data, ev->x, ev->y, &rx, &ry);
    uint8_t p[4];
    write_u16_le(p, rx);
    write_u16_le(p + 2, ry);
    send_frame(data->sock, FRAME_MOUSE_MOVE, p, 4);
    return TRUE;
}

static gboolean on_button(GtkWidget *widget, GdkEventButton *ev, gpointer user_data) {
    LinuxRdpData *data = (LinuxRdpData *)user_data;
    if (data->sock < 0) return FALSE;
    gtk_widget_grab_focus(widget);
    uint16_t rx, ry;
    map_coords(widget, data, ev->x, ev->y, &rx, &ry);
    uint8_t p[6];
    write_u16_le(p, rx);
    write_u16_le(p + 2, ry);
    p[4] = (uint8_t)ev->button;
    p[5] = (ev->type == GDK_BUTTON_PRESS) ? 1 : 0;
    send_frame(data->sock, FRAME_MOUSE_CLICK, p, 6);
    return TRUE;
}

static gboolean on_key(GtkWidget *widget, GdkEventKey *ev, gpointer user_data) {
    LinuxRdpData *data = (LinuxRdpData *)user_data;
    if (data->sock < 0) return FALSE;
    uint8_t p[3];
    write_u16_le(p, (uint16_t)(ev->keyval & 0xFFFF));
    gboolean pressed = (ev->type == GDK_KEY_PRESS);
    p[2] = pressed ? 1 : 0;
    send_frame(data->sock, pressed ? FRAME_KEY_DOWN : FRAME_KEY_UP, p, 3);
    return TRUE;
}

static void linuxrdp_init(RemminaProtocolWidget *gp) {
    LinuxRdpData *data = g_new0(LinuxRdpData, 1);
    data->sock = -1;
    g_mutex_init(&data->frame_mutex);
    g_object_set_data_full(G_OBJECT(gp), "plugin-data", data, g_free);

    data->drawing_area = gtk_drawing_area_new();
    gtk_widget_set_can_focus(data->drawing_area, TRUE);
    gtk_widget_add_events(data->drawing_area,
        GDK_POINTER_MOTION_MASK | GDK_BUTTON_PRESS_MASK | GDK_BUTTON_RELEASE_MASK |
        GDK_KEY_PRESS_MASK | GDK_KEY_RELEASE_MASK);

    g_signal_connect(data->drawing_area, "draw", G_CALLBACK(on_draw), data);
    g_signal_connect(data->drawing_area, "motion-notify-event", G_CALLBACK(on_motion), data);
    g_signal_connect(data->drawing_area, "button-press-event", G_CALLBACK(on_button), data);
    g_signal_connect(data->drawing_area, "button-release-event", G_CALLBACK(on_button), data);
    g_signal_connect(data->drawing_area, "key-press-event", G_CALLBACK(on_key), data);
    g_signal_connect(data->drawing_area, "key-release-event", G_CALLBACK(on_key), data);

    gtk_container_add(GTK_CONTAINER(gp), data->drawing_area);
    gtk_widget_show(data->drawing_area);
}

static gboolean linuxrdp_open_connection(RemminaProtocolWidget *gp) {
    LinuxRdpData *data = (LinuxRdpData *)g_object_get_data(G_OBJECT(gp), "plugin-data");
    if (pthread_create(&data->thread, NULL, linuxrdp_main_thread, gp) != 0) {
        return FALSE;
    }
    return TRUE;
}

static gboolean linuxrdp_close_connection(RemminaProtocolWidget *gp) {
    LinuxRdpData *data = (LinuxRdpData *)g_object_get_data(G_OBJECT(gp), "plugin-data");
    if (data) {
        data->running = FALSE;
        if (data->sock >= 0) {
            shutdown(data->sock, SHUT_RDWR);
            close(data->sock);
            data->sock = -1;
        }
        if (data->thread) {
            pthread_join(data->thread, NULL);
            data->thread = 0;
        }
        g_mutex_lock(&data->frame_mutex);
        if (data->pixbuf) {
            g_object_unref(data->pixbuf);
            data->pixbuf = NULL;
        }
        g_free(data->rgb_fb);
        data->rgb_fb = NULL;
        g_mutex_unlock(&data->frame_mutex);
        g_mutex_clear(&data->frame_mutex);
    }
    return FALSE;
}

static const RemminaProtocolSetting linuxrdp_basic_settings[] = {
    { REMMINA_PROTOCOL_SETTING_TYPE_SERVER, "server", NULL, FALSE, NULL, NULL },
    { REMMINA_PROTOCOL_SETTING_TYPE_TEXT, "port", "Port", FALSE, NULL, NULL },
    { REMMINA_PROTOCOL_SETTING_TYPE_PASSWORD, "password", "Password", FALSE, NULL, NULL },
    { REMMINA_PROTOCOL_SETTING_TYPE_CHECK, "console", "Console session (physical display)", FALSE, NULL, NULL },
    { REMMINA_PROTOCOL_SETTING_TYPE_END, NULL, NULL, FALSE, NULL, NULL }
};

static RemminaProtocolPlugin remmina_plugin_linuxrdp = {
    REMMINA_PLUGIN_TYPE_PROTOCOL,
    "RDTP",
    "Remote Desktop Terminal Protocol",
    "remmina",
    "0.1.0",
    "linuxrdp",
    "linuxrdp",
    linuxrdp_basic_settings,
    NULL,
    REMMINA_PROTOCOL_SSH_SETTING_NONE,
    NULL,
    linuxrdp_init,
    linuxrdp_open_connection,
    linuxrdp_close_connection,
    NULL,
    NULL,
    NULL,
    NULL,
    NULL
};

G_MODULE_EXPORT gboolean remmina_plugin_entry(RemminaPluginService *service) {
    remmina_plugin_service = service;
    if (!service->register_plugin((RemminaPlugin *)&remmina_plugin_linuxrdp)) {
        return FALSE;
    }
    return TRUE;
}

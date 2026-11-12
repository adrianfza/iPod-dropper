/* Test helper: write a reference iTunesDB with libgpod.
 *
 *   mkref <mountpoint> <spec.tsv> <count> [faves]
 *
 * spec.tsv columns (tab separated), one track per line:
 *   title artist album genre composer albumartist track_nr cd_nr tracklen_ms
 *   size ipod_path kind(mp3|aac|wav) year bitrate samplerate vbr dbid time_added
 * Only the first <count> lines are used.  "faves" adds a user playlist holding
 * the first two tracks.
 */
#include <gpod/itdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static gchar *opt(const gchar *s) { return (s && *s) ? g_strdup(s) : NULL; }

int main(int argc, char **argv)
{
    if (argc < 4) { fprintf(stderr, "usage\n"); return 2; }
    const gchar *mp = argv[1];
    int count = atoi(argv[3]);
    gboolean faves = (argc > 4 && !strcmp(argv[4], "faves"));

    Itdb_iTunesDB *db = itdb_new();
    itdb_set_mountpoint(db, mp);

    Itdb_Playlist *mpl = itdb_playlist_new("iPod", FALSE);
    itdb_playlist_set_mpl(mpl);
    itdb_playlist_add(db, mpl, -1);

    gchar *content = NULL;
    if (!g_file_get_contents(argv[2], &content, NULL, NULL)) { fprintf(stderr, "cannot read spec\n"); return 1; }
    gchar **lines = g_strsplit(content, "\n", -1);

    GList *made = NULL;
    for (int i = 0; lines[i] && i < count; i++) {
        if (!*lines[i]) continue;
        gchar **f = g_strsplit(lines[i], "\t", -1);
        if (g_strv_length(f) < 18) { fprintf(stderr, "bad line %d\n", i); return 1; }
        Itdb_Track *t = itdb_track_new();
        t->title = opt(f[0]); t->artist = opt(f[1]); t->album = opt(f[2]);
        t->genre = opt(f[3]); t->composer = opt(f[4]); t->albumartist = opt(f[5]);
        t->track_nr = atoi(f[6]); t->cd_nr = atoi(f[7]);
        t->tracklen = atoi(f[8]); t->size = atoi(f[9]);
        t->ipod_path = g_strdup(f[10]);
        const gchar *kind = f[11];
        const gchar *dot = strrchr(f[10], '.');
        guint32 marker = 0;
        for (int k = 1; k <= 4; k++) {
            marker <<= 8;
            marker |= (dot && strlen(dot) > (size_t)k) ? g_ascii_toupper(dot[k]) : ' ';
        }
        t->filetype_marker = marker;
        t->transferred = TRUE;
        if (!strcmp(kind, "mp3")) { t->filetype = g_strdup("MPEG audio file"); t->type2 = 1; t->unk126 = 0xffff; t->unk144 = 0x000c; }
        else if (!strcmp(kind, "aac")) { t->filetype = g_strdup("AAC audio file"); t->type2 = 0; t->unk126 = 0xffff; t->unk144 = 0x0033; }
        else { t->filetype = g_strdup("WAV audio file"); }
        t->year = atoi(f[12]); t->bitrate = atoi(f[13]); t->samplerate = atoi(f[14]);
        t->samplerate2 = (float)t->samplerate;
        t->type1 = atoi(f[15]) ? 1 : 0;
        t->dbid = g_ascii_strtoull(f[16], NULL, 0);
        t->dbid2 = t->dbid;
        t->time_added = atol(f[17]);
        t->time_modified = 0;
        t->visible = 1;
        t->mark_unplayed = 1;
        t->has_artwork = 2;
        itdb_track_add(db, t, -1);
        itdb_playlist_add_track(mpl, t, -1);
        made = g_list_append(made, t);
        g_strfreev(f);
    }
    if (faves && g_list_length(made) >= 2) {
        Itdb_Playlist *pl = itdb_playlist_new("Faves", FALSE);
        itdb_playlist_add(db, pl, -1);
        itdb_playlist_add_track(pl, g_list_nth_data(made, 0), -1);
        itdb_playlist_add_track(pl, g_list_nth_data(made, 1), -1);
    }
    GError *err = NULL;
    if (!itdb_write(db, &err)) { fprintf(stderr, "write failed: %s\n", err ? err->message : "?"); return 1; }
    itdb_free(db);
    return 0;
}

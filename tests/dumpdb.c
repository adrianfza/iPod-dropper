/* Test helper: read an iPod database with libgpod and print it as TSV.
 *   dumpdb <mountpoint>
 * T lines: tracks   P lines: playlists (name, type, member ids)
 */
#include <gpod/itdb.h>
#include <stdio.h>

#define S(x) ((x) ? (x) : "")

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    GError *err = NULL;
    Itdb_iTunesDB *db = itdb_parse(argv[1], &err);
    if (!db) { fprintf(stderr, "parse failed: %s\n", err ? err->message : "?"); return 1; }

    for (GList *gl = db->tracks; gl; gl = gl->next) {
        Itdb_Track *t = gl->data;
        printf("T\t%u\t%llu\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%u\t%d\t%d\t%d\t%u\t%u\t%u\t%d\t%d\t%u\t%u\t%u\t%d\t%u\n",
               t->id, (unsigned long long)t->dbid, S(t->title), S(t->artist), S(t->album), S(t->genre),
               S(t->composer), S(t->albumartist), S(t->ipod_path), S(t->filetype),
               t->size, t->tracklen, t->track_nr, t->cd_nr, t->year, t->bitrate, t->samplerate,
               t->type1, t->type2, t->visible, t->mark_unplayed, t->filetype_marker,
               t->compilation, (unsigned)t->time_added);
    }
    for (GList *gl = db->playlists; gl; gl = gl->next) {
        Itdb_Playlist *p = gl->data;
        printf("P\t%s\t%d", S(p->name), p->type);
        for (GList *m = p->members; m; m = m->next)
            printf("\t%u", ((Itdb_Track *)m->data)->id);
        printf("\n");
    }
    itdb_free(db);
    return 0;
}

#include <gpod/itdb.h>
#include <stdio.h>
int main(void) {
    const Itdb_IpodInfo *t = itdb_info_get_ipod_info_table();
    for (; t->model_number; t++)
        printf("%s\t%g\t%s\t%s\t%u\n", t->model_number, t->capacity,
               itdb_info_get_ipod_model_name_string(t->ipod_model),
               itdb_info_get_ipod_generation_string(t->ipod_generation), t->musicdirs);
    return 0;
}

import { computed, onMounted, onScopeDispose, ref, shallowRef, watch, type Ref } from "vue";
import { listSites, type SitesList, type SitesQuery } from "../api/sites";

export function useSitesListData(
  query: Ref<SitesQuery>,
  queryKey: Ref<string>,
  setPage: (page: number) => Promise<void>,
) {
  const result = shallowRef<SitesList>();
  const readyKey = ref<string>();
  const loading = ref(false);
  const error = ref("");
  const current = computed(() => readyKey.value === queryKey.value ? result.value : undefined);
  const categories = computed(() => result.value?.categories ?? []);
  let request: AbortController | undefined;
  let pollTimer: number | undefined;

  async function load(background = false) {
    if (background && request) return;
    request?.abort();
    const controller = new AbortController();
    request = controller;
    const key = queryKey.value;
    const params = query.value;
    if (!background) {
      loading.value = true;
      error.value = "";
    }
    try {
      const data = await listSites(params, controller.signal);
      if (controller.signal.aborted || key !== queryKey.value) return;
      const lastPage = Math.max(1, Math.ceil(data.total / params.pageSize));
      if (params.page > lastPage) {
        await setPage(lastPage);
        return;
      }
      result.value = data;
      readyKey.value = key;
    } catch (cause) {
      if (!background && !controller.signal.aborted && key === queryKey.value) {
        error.value = (cause as Error).message;
      }
    } finally {
      if (request === controller) {
        loading.value = false;
        request = undefined;
      }
    }
  }

  watch(queryKey, () => void load(), { immediate: true });
  onMounted(() => {
    pollTimer = window.setInterval(() => {
      if (current.value?.items.some((row) => row.active_job || row.active_run)) void load(true);
    }, 3000);
  });
  onScopeDispose(() => {
    request?.abort();
    window.clearInterval(pollTimer);
  });

  return { current, categories, readyKey, loading, error, reload: () => load() };
}

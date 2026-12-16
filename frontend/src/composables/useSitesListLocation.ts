import { computed, shallowRef, watch } from "vue";
import { useRoute, useRouter, type LocationQuery } from "vue-router";
import { SITE_STATUS_META } from "../api";
import type { SiteFilters, SitesQuery } from "../api/sites";

export const SITES_PAGE_SIZES = [20, 50, 100];
export const SITES_DEFAULT_PAGE_SIZE = 50;
const queryKeys = ["q", "status", "category", "coverage", "page", "page_size"];
const storageKey = "vk-v2:sites-last-query";

function parseQuery(query: LocationQuery): SitesQuery {
  const text = (key: string) => typeof query[key] === "string" ? query[key] : "";
  const pageText = text("page");
  const page = Number(pageText);
  const pageSize = Number(text("page_size"));
  const status = text("status");
  return {
    q: text("q"),
    category: text("category"),
    status: Object.hasOwn(SITE_STATUS_META, status) ? status : "",
    coverageOnly: text("coverage") === "1",
    page: /^\d+$/.test(pageText) && Number.isSafeInteger(page) && page > 0 && page <= Math.floor(Number.MAX_SAFE_INTEGER / 100) ? page : 1,
    pageSize: SITES_PAGE_SIZES.includes(pageSize) ? pageSize : SITES_DEFAULT_PAGE_SIZE,
  };
}

function encodeQuery(query: SitesQuery): Record<string, string> {
  const result: Record<string, string> = {};
  if (query.q) result.q = query.q;
  if (query.status) result.status = query.status;
  if (query.category) result.category = query.category;
  if (query.coverageOnly) result.coverage = "1";
  if (query.page !== 1) result.page = String(query.page);
  if (query.pageSize !== SITES_DEFAULT_PAGE_SIZE) result.page_size = String(query.pageSize);
  return result;
}

function readLastQuery() {
  try {
    return encodeQuery(parseQuery(JSON.parse(sessionStorage.getItem(storageKey) || "{}")));
  } catch {
    return {};
  }
}

const lastQuery = shallowRef(readLastQuery());

export function useSitesListReturn() {
  return computed(() => ({ name: "sites", query: lastQuery.value }));
}

export function useSitesListLocation() {
  const route = useRoute();
  const router = useRouter();
  const query = computed(() => parseQuery(route.query));
  const filterKey = computed(() => {
    const { q, category, status, coverageOnly } = query.value;
    return JSON.stringify([q, category, status, coverageOnly]);
  });
  const queryKey = computed(() => new URLSearchParams(encodeQuery(query.value)).toString());
  let pending: SitesQuery | undefined;

  watch(queryKey, () => {
    if (route.name !== "sites") return;
    lastQuery.value = encodeQuery(query.value);
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(lastQuery.value));
    } catch {}
  }, { immediate: true, flush: "sync" });

  async function replace(patch: Partial<SitesQuery>) {
    const next = { ...(pending ?? query.value), ...patch };
    const routeQuery = { ...route.query };
    for (const key of queryKeys) delete routeQuery[key];
    Object.assign(routeQuery, encodeQuery(next));
    pending = next;
    try {
      await router.replace({ name: "sites", query: routeQuery, hash: route.hash });
    } finally {
      if (pending === next) pending = undefined;
    }
  }

  return {
    query,
    queryKey,
    filterKey,
    setFilters: (filters: Partial<SiteFilters>) => replace({ ...filters, page: 1 }),
    setPage: (page: number) => replace({ page }),
    setPageSize: (pageSize: number) => replace({ pageSize, page: 1 }),
  };
}

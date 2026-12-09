import { computed, ref, watch, type Ref } from "vue";

export function useClientPagination<T>(items: Ref<T[] | undefined | null>, initialPageSize = 20) {
  const page = ref(1);
  const pageSize = ref(initialPageSize);

  const list = computed(() => items.value ?? []);
  const total = computed(() => list.value.length);
  const totalPages = computed(() => Math.max(1, Math.ceil(total.value / Math.max(1, pageSize.value))));

  watch([total, pageSize], () => {
    if (page.value > totalPages.value) {
      page.value = totalPages.value;
    } else if (page.value < 1) {
      page.value = 1;
    }
  });

  const pagedItems = computed(() => {
    const start = (page.value - 1) * pageSize.value;
    return list.value.slice(start, start + pageSize.value);
  });

  function setPage(nextPage: number) {
    page.value = Math.min(Math.max(1, nextPage), totalPages.value);
  }

  function setPageSize(nextSize: number) {
    pageSize.value = Math.max(1, nextSize);
    page.value = 1;
  }

  return {
    page,
    pageSize,
    total,
    totalPages,
    pagedItems,
    setPage,
    setPageSize,
  };
}

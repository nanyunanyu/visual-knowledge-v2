import { onBeforeUnmount, onMounted, watch, type Ref } from "vue";
import { onBeforeRouteLeave } from "vue-router";

interface ListPosition {
  windowTop: number;
  tableTop: number;
  tableLeft: number;
  rowId?: string;
  rowOffset?: number;
}

const storagePrefix = "vk-v2:sites-position:";

function savedPosition(key: string): ListPosition | undefined {
  try {
    const position = JSON.parse(sessionStorage.getItem(storagePrefix + key) || "null") as ListPosition | null;
    if (position && [position.windowTop, position.tableTop, position.tableLeft].every(
      (value) => Number.isFinite(value) && value >= 0,
    )) return position;
  } catch {}
}

function contentTop(table: HTMLElement) {
  const header = table.querySelector("thead");
  return Math.max(table.getBoundingClientRect().top, header?.getBoundingClientRect().bottom ?? 0);
}

export function useSitesListScroll(
  queryKey: Ref<string>,
  readyKey: Ref<string | undefined>,
  scroller: Ref<HTMLElement | undefined>,
) {
  const entryKey = queryKey.value;
  let active: { key: string; element: HTMLElement; windowTop: number } | undefined;
  let entryRestored = false;
  let saveFrame = 0;
  let restoreFrame = 0;

  function save() {
    if (!active) return;
    const { element, key } = active;
    const top = contentTop(element);
    const anchor = Array.from(element.querySelectorAll<HTMLElement>("[data-site-row]"))
      .find((row) => row.getBoundingClientRect().bottom > top);
    // Moving focus to the sticky sidebar can scroll the document to its start.
    if (window.scrollY !== 0 || !document.activeElement?.closest("aside")) active.windowTop = window.scrollY;
    const position: ListPosition = {
      windowTop: active.windowTop,
      tableTop: element.scrollTop,
      tableLeft: element.scrollLeft,
      rowId: anchor?.dataset.siteRow,
      rowOffset: anchor ? anchor.getBoundingClientRect().top - top : undefined,
    };
    try {
      sessionStorage.setItem(storagePrefix + key, JSON.stringify(position));
    } catch {}
  }

  function scheduleSave() {
    if (saveFrame || !active) return;
    saveFrame = window.requestAnimationFrame(() => {
      saveFrame = 0;
      save();
    });
  }

  function stopTracking() {
    if (active) {
      save();
      active.element.removeEventListener("scroll", scheduleSave);
      active = undefined;
    }
    window.cancelAnimationFrame(saveFrame);
    window.cancelAnimationFrame(restoreFrame);
    saveFrame = 0;
    restoreFrame = 0;
  }

  watch(queryKey, stopTracking, { flush: "sync" });
  watch([queryKey, readyKey, scroller], ([key, ready, element]) => {
    if (!element || key !== ready || active?.key === key) return;
    const position = !entryRestored && key === entryKey ? savedPosition(key) : undefined;
    restoreFrame = window.requestAnimationFrame(() => {
      restoreFrame = 0;
      if (key !== queryKey.value || element !== scroller.value) return;
      entryRestored = true;
      element.scrollTop = position?.tableTop ?? 0;
      element.scrollLeft = position?.tableLeft ?? 0;
      if (position?.rowId && typeof position.rowOffset === "number" && Number.isFinite(position.rowOffset)) {
        const anchor = Array.from(element.querySelectorAll<HTMLElement>("[data-site-row]"))
          .find((row) => row.dataset.siteRow === position.rowId);
        if (anchor) element.scrollTop += anchor.getBoundingClientRect().top - contentTop(element) - position.rowOffset;
      }
      window.scrollTo({ top: position?.windowTop ?? 0, left: 0, behavior: "instant" });
      active = { key, element, windowTop: window.scrollY };
      element.addEventListener("scroll", scheduleSave, { passive: true });
    });
  }, { flush: "post" });

  onMounted(() => {
    window.addEventListener("scroll", scheduleSave, { passive: true });
    window.addEventListener("pagehide", save);
  });
  onBeforeRouteLeave(stopTracking);
  onBeforeUnmount(() => {
    stopTracking();
    window.removeEventListener("scroll", scheduleSave);
    window.removeEventListener("pagehide", save);
  });
}

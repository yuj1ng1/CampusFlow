import { watch } from 'vue'

/** 在当前页面存在未完成任务时定期刷新，避免重叠请求。 */
export function usePolling(
  enabled: () => boolean,
  refresh: () => Promise<unknown>,
  interval = 4_000,
): void {
  watch(
    enabled,
    (active, _, onCleanup) => {
      if (!active) return
      let refreshing = false
      const timer = window.setInterval(async () => {
        if (refreshing) return
        refreshing = true
        try {
          await refresh()
        } finally {
          refreshing = false
        }
      }, interval)
      onCleanup(() => window.clearInterval(timer))
    },
    { immediate: true },
  )
}

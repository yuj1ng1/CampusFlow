import { onScopeDispose, ref, shallowRef } from 'vue'
import { errorText } from '../api/http'

/** 只接受最新读请求的结果，切换筛选条件或离开页面时取消旧请求。 */
export function useQuery<Input, Result>(
  read: (input: Input, signal: AbortSignal) => Promise<Result>,
) {
  const data = shallowRef<Result | null>(null)
  const busy = ref(false)
  const error = ref('')
  let current: AbortController | undefined

  function clear(): void {
    current?.abort()
    data.value = null
    busy.value = false
    error.value = ''
  }

  async function refresh(input: Input, replace = false): Promise<void> {
    current?.abort()
    const request = new AbortController()
    current = request
    if (replace) data.value = null
    busy.value = true
    error.value = ''
    try {
      const result = await read(input, request.signal)
      if (!request.signal.aborted) data.value = result
    } catch (failure) {
      if (!request.signal.aborted) error.value = errorText(failure)
    } finally {
      if (!request.signal.aborted) busy.value = false
    }
  }

  onScopeDispose(() => current?.abort())
  return { data, busy, error, refresh, clear }
}

import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '../api/auth'
import type { UserProfile } from '../api/auth'
import { errorText } from '../api/http'

export const TOKEN_KEY = 'campusflow.access_token'

/** 令牌存于当前标签页，刷新和进入受保护页面时向服务端核对身份。 */
export const useAuthStore = defineStore('auth', () => {
  const token = ref(sessionStorage.getItem(TOKEN_KEY))
  const user = ref<UserProfile | null>(null)
  const validationError = ref('')
  const isAdmin = computed(() => user.value?.role === 'teacher_admin')
  let verification: { token: string; result: Promise<boolean> } | undefined
  let revision = 0

  async function signIn(username: string, password: string): Promise<void> {
    const current = ++revision
    const response = await api.login(username, password)
    if (current !== revision) return
    sessionStorage.setItem(TOKEN_KEY, response.access_token)
    token.value = response.access_token
    user.value = response.user
    validationError.value = ''
  }

  function signOut(): void {
    revision++
    sessionStorage.removeItem(TOKEN_KEY)
    token.value = null
    user.value = null
    validationError.value = ''
  }

  function expire(sentToken: string): void {
    if (sentToken !== token.value) return
    signOut()
    validationError.value = '登录已过期，请重新登录'
  }

  function verify(): Promise<boolean> {
    const currentToken = token.value
    if (!currentToken) return Promise.resolve(false)
    if (verification?.token === currentToken) return verification.result

    const result = api
      .readProfile()
      .then((profile) => {
        if (token.value !== currentToken) return false
        user.value = profile
        validationError.value = ''
        return true
      })
      .catch((error: unknown) => {
        if (token.value === currentToken) {
          user.value = null
          validationError.value = errorText(error)
        }
        return false
      })
      .finally(() => {
        if (verification?.result === result) verification = undefined
      })
    verification = { token: currentToken, result }
    return result
  }

  return { token, user, isAdmin, validationError, signIn, signOut, expire, verify }
})

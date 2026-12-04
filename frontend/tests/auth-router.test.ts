import { AxiosError } from 'axios'
import type { AxiosAdapter, AxiosResponse } from 'axios'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Role, UserProfile } from '../src/api/auth'
import { bindAuth, http, responseError } from '../src/api/http'
import { createWorkspaceRouter } from '../src/router'
import { TOKEN_KEY, useAuthStore } from '../src/stores/auth'

vi.mock('../src/views/LoginView.vue', () => ({ default: {} }))
vi.mock('../src/views/ChatWorkspace.vue', () => ({ default: {} }))
vi.mock('../src/views/EvalDashboard.vue', () => ({ default: {} }))

const originalAdapter = http.defaults.adapter

function profile(role: Role): UserProfile {
  return {
    id: 1,
    username: 'fixture',
    display_name: '测试账号',
    role,
    student_no: role === 'student' ? 'demo' : null,
  }
}

describe('认证恢复与角色路由', () => {
  let pinia: ReturnType<typeof createPinia>
  let role: Role
  let unauthorized: boolean
  let adapter: AxiosAdapter

  beforeEach(() => {
    role = 'student'
    unauthorized = false
    sessionStorage.clear()
    pinia = createPinia()
    setActivePinia(pinia)
    adapter = vi.fn(async (config) => {
      const status = unauthorized ? 401 : 200
      const user = profile(role)
      const response: AxiosResponse = {
        config,
        status,
        statusText: String(status),
        headers: {},
        data: unauthorized
          ? { message: '登录已过期', code: 'AUTH_REQUIRED' }
          : config.url === '/auth/login'
            ? { access_token: 'fresh-test-token', token_type: 'bearer', user }
            : user,
      }
      if (status === 401) throw new AxiosError('401', undefined, config, undefined, response)
      return response
    })
    http.defaults.adapter = adapter
  })

  afterEach(() => {
    http.defaults.adapter = originalAdapter
  })

  function configure() {
    const auth = useAuthStore(pinia)
    bindAuth({ token: () => auth.token, expire: auth.expire })
    return auth
  }

  it('未登录直访入口会到登录页', async () => {
    configure()
    const router = createWorkspaceRouter(pinia, vi.fn(), createMemoryHistory())
    await router.push('/chat')
    expect(router.currentRoute.value.name).toBe('login')
    expect(adapter).not.toHaveBeenCalled()
  })

  it('刷新从 /me 恢复身份，学生被拦截后进入问答；角色改变后可进入管理页', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'restored-test-token')
    const auth = configure()
    const onDenied = vi.fn()
    const router = createWorkspaceRouter(pinia, onDenied, createMemoryHistory())
    await router.push('/approvals')
    expect(router.currentRoute.value.name).toBe('chat')
    expect(auth.user?.role).toBe('student')
    expect(onDenied).toHaveBeenCalledOnce()
    expect(adapter).toHaveBeenCalledWith(expect.objectContaining({ url: '/auth/me' }))

    role = 'teacher_admin'
    await router.push('/eval')
    expect(router.currentRoute.value.name).toBe('eval')
    expect(auth.isAdmin).toBe(true)
  })

  it('登录后注入 Authorization，401 清除令牌、资料及标签页存储', async () => {
    const auth = configure()
    await auth.signIn('fixture', 'test-only-input')
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe('fresh-test-token')
    expect(auth.user?.username).toBe('fixture')
    responseError(401, {}, 'earlier-test-token')
    expect(auth.token).toBe('fresh-test-token')

    unauthorized = true
    await expect(auth.verify()).resolves.toBe(false)
    expect(vi.mocked(adapter).mock.calls.at(-1)?.[0].headers.get('Authorization')).toBe(
      'Bearer fresh-test-token',
    )
    expect(auth.token).toBeNull()
    expect(auth.user).toBeNull()
    expect(auth.validationError).toContain('登录已过期')
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
  })
})

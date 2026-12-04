import axios from 'axios'

/** 保留 HTTP 状态与业务错误码，统一向界面提供可读说明。 */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

interface AuthAccess {
  token: () => string | null
  expire: (token: string) => void
}

let auth: AuthAccess = { token: () => null, expire: () => undefined }

/** REST 和 SSE 共用凭据读取与过期处理。 */
export function bindAuth(access: AuthAccess): void {
  auth = access
}

export function accessToken(): string | null {
  return auth.token()
}

export function responseError(status: number, data: unknown, sentToken: string | null): ApiError {
  // 旧请求的 401 不能清理后来重新登录取得的身份。
  if (status === 401 && sentToken !== null && sentToken === auth.token()) {
    auth.expire(sentToken)
  }

  const fallback =
    status === 401
      ? '身份验证失败，请重新登录'
      : status === 403
        ? '当前账号没有操作权限'
        : status === 413
          ? '上传文件超过大小上限'
          : '请求暂未完成，请稍后重试'
  const body = isRecord(data) ? data : {}
  return new ApiError(
    status,
    typeof body.code === 'string' ? body.code : 'HTTP_ERROR',
    typeof body.message === 'string' ? body.message : fallback,
  )
}

export function errorText(error: unknown): string {
  return error instanceof ApiError ? error.message : '连接暂不可用，请检查服务后重试'
}

export const http = axios.create({ baseURL: '/api/v1', timeout: 20_000 })

http.interceptors.request.use((config) => {
  const token = accessToken()
  if (token && config.url !== '/auth/login') {
    config.headers.set('Authorization', 'Bearer ' + token)
  }
  return config
})

http.interceptors.response.use(undefined, (error: unknown) => {
  if (!axios.isAxiosError(error) || axios.isCancel(error)) {
    return Promise.reject(error)
  }
  if (!error.response) {
    const timedOut = error.code === 'ECONNABORTED'
    return Promise.reject(
      new ApiError(
        0,
        timedOut ? 'REQUEST_TIMEOUT' : 'NETWORK_ERROR',
        timedOut ? '请求超时，请刷新状态后重试' : '连接暂不可用，请检查服务后重试',
      ),
    )
  }
  const authorization = error.config?.headers.get('Authorization')
  const sentToken = typeof authorization === 'string' ? authorization.slice(7) : null
  return Promise.reject(responseError(error.response.status, error.response.data, sentToken))
})

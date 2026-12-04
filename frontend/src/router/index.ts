import { createRouter, createWebHistory } from 'vue-router'
import type { RouterHistory } from 'vue-router'
import type { Pinia } from 'pinia'
import { useAuthStore } from '../stores/auth'

declare module 'vue-router' {
  interface RouteMeta {
    admin?: boolean
    title?: string
  }
}

/** 先校验服务端身份，再使用同一角色约束页面及导航。 */
export function createWorkspaceRouter(
  pinia: Pinia,
  onDenied: () => void,
  history: RouterHistory = createWebHistory(),
) {
  const auth = useAuthStore(pinia)
  const router = createRouter({
    history,
    routes: [
      { path: '/', redirect: { name: 'chat' } },
      {
        path: '/login',
        name: 'login',
        component: () => import('../views/LoginView.vue'),
        meta: { title: '登录' },
      },
      {
        path: '/chat',
        name: 'chat',
        component: () => import('../views/ChatWorkspace.vue'),
        meta: { title: '教务问答' },
      },
      {
        path: '/kb',
        name: 'kb',
        component: () => import('../views/KnowledgeBase.vue'),
        meta: { title: '知识库' },
      },
      {
        path: '/approvals',
        name: 'approvals',
        component: () => import('../views/ApprovalCenter.vue'),
        meta: { admin: true, title: '审批中心' },
      },
      {
        path: '/eval',
        name: 'eval',
        component: () => import('../views/EvalDashboard.vue'),
        meta: { admin: true, title: '评测看板' },
      },
      { path: '/:pathMatch(.*)*', redirect: { name: 'chat' } },
    ],
  })

  router.beforeEach(async (to) => {
    if (to.name === 'login') {
      if (!auth.validationError && (await auth.verify())) return { name: 'chat' }
      return true
    }
    if (!(await auth.verify())) return { name: 'login' }
    if (to.meta.admin && !auth.isAdmin) {
      onDenied()
      return { name: 'chat' }
    }
    return true
  })
  router.afterEach((to, _from, failure) => {
    if (!failure) document.title = (to.meta.title ?? '教务工作台') + ' · CampusFlow'
  })
  return router
}

import { createApp, watch } from 'vue'
import { createPinia } from 'pinia'
import { ElMessage } from 'element-plus'
import App from './App.vue'
import { bindAuth } from './api/http'
import { createWorkspaceRouter } from './router'
import { useAuthStore } from './stores/auth'
import { useChatStore } from './stores/chat'
import { useTicketStore } from './stores/ticket'
import 'element-plus/es/components/message/style/css'
import './styles.css'

const pinia = createPinia()
const auth = useAuthStore(pinia)
const chat = useChatStore(pinia)
const tickets = useTicketStore(pinia)
const router = createWorkspaceRouter(pinia, () => ElMessage.warning('此页面需要教务管理员权限'))

bindAuth({
  token: () => auth.token,
  expire: (token) => {
    auth.expire(token)
    if (router.currentRoute.value.name !== 'login') void router.replace({ name: 'login' })
  },
})

watch(
  () => auth.user && auth.user.id + ':' + auth.user.role,
  (_scope, previous) => {
    if (previous) {
      chat.reset()
      tickets.reset()
    }
  },
  { flush: 'sync' },
)

createApp(App).use(pinia).use(router).mount('#app')

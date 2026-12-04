<script setup lang="ts">
import {
  ChatDotSquare,
  Collection,
  DataAnalysis,
  DocumentChecked,
  SwitchButton,
  User,
} from '@element-plus/icons-vue'
import { computed } from 'vue'
import { RouterLink, RouterView, useRouter } from 'vue-router'
import CampusMark from './components/CampusMark.vue'
import { useAuthStore } from './stores/auth'

const auth = useAuthStore()
const router = useRouter()
const navigation = [
  { name: 'chat', title: '教务问答', icon: ChatDotSquare },
  { name: 'kb', title: '知识库', icon: Collection },
  { name: 'approvals', title: '审批中心', icon: DocumentChecked, admin: true },
  { name: 'eval', title: '评测看板', icon: DataAnalysis, admin: true },
]

const allowedNavigation = computed(() => navigation.filter((item) => !item.admin || auth.isAdmin))
const identity = computed(() => (auth.user ? auth.user.id + ':' + auth.user.role : 'guest'))

function logout(): void {
  auth.signOut()
  void router.replace({ name: 'login' })
}
</script>

<template>
  <a class="skip-link" href="#workspace-main">跳到主要内容</a>
  <header v-if="$route.name && $route.name !== 'login' && auth.user" class="topbar">
    <RouterLink :to="{ name: 'chat' }" class="brand" aria-label="CampusFlow 教务问答主页">
      <CampusMark />
      <span>
        <strong>CampusFlow</strong>
        <small>高校教务工作台</small>
      </span>
    </RouterLink>

    <nav class="topbar-nav" aria-label="工作台导航">
      <RouterLink v-for="item in allowedNavigation" :key="item.name" :to="{ name: item.name }">
        <component :is="item.icon" class="icon" />
        {{ item.title }}
      </RouterLink>
    </nav>

    <div class="profile">
      <span class="profile-icon"><User class="icon" /></span>
      <span class="profile-text">
        <strong>{{ auth.user.display_name }}</strong>
        <small>{{ auth.isAdmin ? '教务管理员' : '学生' }}</small>
      </span>
      <button
        class="btn icon-btn"
        type="button"
        title="退出登录"
        aria-label="退出登录"
        @click="logout"
      >
        <SwitchButton class="icon" />
      </button>
    </div>
  </header>

  <main id="workspace-main" class="workspace-main" tabindex="-1">
    <RouterView v-slot="{ Component }">
      <component :is="Component" :key="identity" />
    </RouterView>
  </main>
</template>

<style scoped>
.skip-link {
  position: fixed;
  z-index: 3000;
  top: 8px;
  left: 8px;
  transform: translateY(-150%);
}
.skip-link:focus {
  transform: none;
  padding: 10px 16px;
  border-radius: 8px;
  background: white;
}
.topbar {
  position: sticky;
  top: 0;
  z-index: 20;
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  gap: 24px;
  min-height: var(--topbar-height);
  padding: 0 32px;
  background: var(--paper);
  border-bottom: 1px solid var(--line);
}
.brand {
  display: inline-flex;
  align-items: center;
  gap: 11px;
  width: max-content;
}
.brand strong,
.profile strong {
  display: block;
  color: var(--ink);
  line-height: 1.4;
}
.brand strong {
  font-size: 18px;
  letter-spacing: -0.025em;
}
.brand small,
.profile small {
  display: block;
  color: var(--muted);
  font-size: 11px;
}
.topbar-nav {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.topbar-nav a {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 9px 16px;
  border-radius: 8px;
  color: var(--muted);
  font-weight: 600;
  white-space: nowrap;
}
.topbar-nav a:hover {
  color: var(--accent);
  background: var(--tint);
}
.topbar-nav .router-link-active {
  color: var(--accent);
  background: var(--tint);
}
.profile {
  display: flex;
  align-items: center;
  justify-self: end;
  gap: 9px;
  min-width: 0;
}
.profile-icon {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border: 1px solid var(--line);
  border-radius: 50%;
  color: var(--accent);
  background: var(--tint);
}
.profile-text {
  max-width: 145px;
  overflow: hidden;
}
.profile-text strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}
.profile .icon-btn {
  margin-left: 4px;
}
.workspace-main:focus {
  outline: none;
}
@media (max-width: 1050px) {
  .topbar {
    gap: 12px;
    padding-inline: 18px;
  }
  .topbar-nav a {
    padding-inline: 10px;
  }
}
@media (max-width: 760px) {
  .topbar {
    grid-template-columns: 1fr auto;
    gap: 6px;
    padding: 10px 14px 7px;
  }
  .topbar-nav {
    grid-row: 2;
    grid-column: 1 / -1;
    gap: 3px;
    overflow-x: auto;
  }
  .topbar-nav a {
    justify-content: center;
    gap: 5px;
    min-height: 34px;
    padding: 6px 7px;
    font-size: 12px;
  }
  .brand > span small {
    display: none;
  }
  .profile-icon {
    display: none;
  }
  .profile-text {
    max-width: 110px;
  }
}
@media (max-width: 360px) {
  .topbar-nav a {
    gap: 4px;
    padding-inline: 4px;
  }
}
</style>

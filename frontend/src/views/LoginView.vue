<script setup lang="ts">
import {
  ArrowRight,
  Collection,
  DocumentChecked,
  Hide,
  Key,
  Loading,
  Lock,
  Management,
  User,
  View,
  Warning,
} from '@element-plus/icons-vue'
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { errorText } from '../api/http'
import CampusMark from '../components/CampusMark.vue'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()
const username = ref('')
const password = ref('')
const reveal = ref(false)
const busy = ref(false)
const error = ref('')
const passwordInput = ref<HTMLInputElement>()

const roles = [
  { username: 'student_demo', title: '学生', icon: User, detail: '查询公开制度与本人的预审进度' },
  {
    username: 'admin_demo',
    title: '教务管理员',
    icon: Management,
    detail: '管理知识库、审批工单和查看评测',
  },
]

function choose(usernameValue: string): void {
  username.value = usernameValue
  password.value = ''
  error.value = ''
  passwordInput.value?.focus()
}

async function submit(): Promise<void> {
  if (busy.value) return
  if (!username.value.trim() || !password.value) {
    error.value = '请输入用户名和密码'
    return
  }
  busy.value = true
  error.value = ''
  try {
    await auth.signIn(username.value.trim(), password.value)
    password.value = ''
    await router.replace({ name: 'chat' })
  } catch (failure) {
    error.value = errorText(failure)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="login-layout">
    <section class="login-intro">
      <div class="login-brand"><CampusMark />CampusFlow</div>
      <div class="intro-content">
        <h1>高校教务<br class="intro-break" />工作台</h1>
        <p>查阅制度原文、核对学业条件，<br class="intro-break" />提交申请并跟进人工审批。</p>
        <div class="intro-features">
          <span><Collection class="icon" /> 教务制度与原文引用</span>
          <span><DocumentChecked class="icon" /> 学业核验与预审回执</span>
        </div>
      </div>
    </section>

    <section class="login-content" aria-labelledby="login-title">
      <div class="login-form-wrap">
        <span class="login-symbol"><Lock class="icon" /></span>
        <h2 id="login-title">登录工作台</h2>
        <p class="muted">使用已分配的账号和密码登录。</p>

        <form class="login-form stack" @submit.prevent="submit">
          <div v-if="error || auth.validationError" class="alert" role="alert">
            <Warning class="icon" /> {{ error || auth.validationError }}
          </div>
          <div class="field">
            <label for="login-username">用户名</label>
            <div class="login-input">
              <User class="input-icon icon" />
              <input
                id="login-username"
                v-model="username"
                autocomplete="username"
                placeholder="输入用户名"
                maxlength="64"
                :disabled="busy"
                required
              />
            </div>
          </div>
          <div class="field">
            <label for="login-password">密码</label>
            <div class="login-input">
              <Key class="input-icon icon" />
              <input
                id="login-password"
                ref="passwordInput"
                v-model="password"
                autocomplete="current-password"
                :type="reveal ? 'text' : 'password'"
                placeholder="输入密码"
                maxlength="256"
                :disabled="busy"
                required
              />
              <button
                class="btn icon-btn reveal"
                type="button"
                :aria-pressed="reveal"
                :aria-label="reveal ? '隐藏密码' : '显示密码'"
                @click="reveal = !reveal"
              >
                <component :is="reveal ? Hide : View" class="icon" />
              </button>
            </div>
          </div>
          <button class="btn primary submit" type="submit" :disabled="busy">
            <Loading v-if="busy" class="icon spin" />
            {{ busy ? '正在登录' : '登录' }}
            <ArrowRight v-if="!busy" class="icon" />
          </button>
        </form>

        <section class="demo-roles" aria-labelledby="demo-title">
          <h3 id="demo-title">演示账号</h3>
          <div class="demo-grid">
            <button
              v-for="role in roles"
              :key="role.username"
              type="button"
              class="demo-card"
              :disabled="busy"
              @click="choose(role.username)"
            >
              <span class="demo-role"
                ><component :is="role.icon" class="icon" />{{ role.title }}</span
              >
              <code>{{ role.username }}</code>
              <small>{{ role.detail }}</small>
            </button>
          </div>
        </section>
      </div>
    </section>
  </div>
</template>

<style scoped>
.login-layout {
  display: grid;
  grid-template-columns: 0.92fr 1.08fr;
  min-height: 100dvh;
}
.login-intro {
  display: flex;
  flex-direction: column;
  padding: 52px clamp(25px, 6vw, 95px);
  color: white;
  background: var(--navy);
}
.login-brand {
  display: flex;
  align-items: center;
  gap: 11px;
  font-size: 21px;
  font-weight: 700;
  letter-spacing: -0.025em;
}
.intro-content {
  margin-block: auto;
  padding-block: 64px;
}
.intro-content h1 {
  color: white;
  font-size: clamp(37px, 5.3vw, 76px);
  line-height: 1.18;
  letter-spacing: -0.055em;
}
.intro-content p {
  margin-block: 25px;
  color: #cdd8f0;
  font-size: clamp(15px, 1.7vw, 20px);
  line-height: 1.8;
}
.intro-features {
  display: grid;
  gap: 10px;
  margin-top: 34px;
  color: #e8eeff;
  font-size: 13px;
}
.intro-features span {
  display: flex;
  align-items: center;
  gap: 9px;
}
.intro-features .icon {
  color: #b4c3ff;
}
.login-content {
  display: grid;
  place-items: center;
  padding: 36px;
  background: var(--paper);
}
.login-form-wrap {
  width: min(100%, 430px);
}
.login-symbol {
  display: grid;
  place-items: center;
  width: 48px;
  height: 48px;
  margin-bottom: 16px;
  border-radius: 13px;
  color: var(--accent);
  background: var(--tint);
}
.login-symbol .icon {
  width: 24px;
  height: 24px;
}
.login-form-wrap h2 {
  font-size: 31px;
  letter-spacing: -0.03em;
}
.login-form-wrap > p {
  margin-top: 6px;
}
.login-form {
  margin-top: 24px;
}
.login-input {
  position: relative;
}
.login-input input:not([type='radio']) {
  height: 46px;
  padding-inline: 37px 42px;
}
.input-icon {
  position: absolute;
  inset: 15px auto auto 12px;
  color: var(--muted);
  pointer-events: none;
}
.reveal {
  position: absolute;
  inset: 5px 4px auto auto;
}
.submit {
  min-height: 44px;
  margin-top: 4px;
}
.demo-roles {
  margin-top: 25px;
  padding-top: 19px;
  border-top: 1px solid var(--line);
}
.demo-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px;
  margin-top: 10px;
}
.demo-card {
  display: grid;
  padding: 11px;
  gap: 3px;
  text-align: left;
  color: var(--body);
  background: var(--canvas);
  border: 1px solid var(--line);
  border-radius: 9px;
  transition:
    border-color 180ms,
    background-color 180ms;
}
.demo-card:hover:not(:disabled) {
  border-color: #bfcaf5;
  background: var(--tint);
}
.demo-role {
  display: flex;
  gap: 5px;
  align-items: center;
  color: var(--ink);
  font-weight: 650;
}
.demo-role .icon {
  color: var(--accent);
}
.demo-card code {
  color: var(--accent);
  font-size: 12px;
}
.demo-card small {
  color: var(--muted);
  font-size: 11px;
}
@media (max-width: 760px) {
  .login-layout {
    grid-template-columns: 1fr;
    grid-template-rows: auto 1fr;
  }
  .login-intro {
    padding: 18px 22px 24px;
  }
  .intro-content {
    margin: 18px 0 0;
    padding: 0;
  }
  .intro-content h1 {
    font-size: 30px;
  }
  .intro-content p {
    margin: 6px 0 0;
    font-size: 14px;
  }
  .intro-break,
  .intro-features {
    display: none;
  }
  .login-content {
    padding: 24px 20px 32px;
  }
  .login-symbol {
    display: none;
  }
}
</style>

<script setup lang="ts">
import { computed } from 'vue'
import { statuses } from '../utils/presentation'
import type { StatusValue } from '../utils/presentation'

const props = defineProps<{ value: StatusValue }>()
const status = computed(() => statuses[props.value])
</script>

<template>
  <span class="status" :class="status.tone">
    <component :is="status.icon" class="icon" aria-hidden="true" />
    {{ status.label }}
  </span>
</template>

<style scoped>
.status {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-height: 23px;
  padding: 2px 7px;
  border: 1px solid transparent;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.28;
  white-space: nowrap;
}
.muted {
  color: #56647d;
  background: #f0f3f8;
  border-color: #e6ebf3;
}
.info {
  color: #354aaf;
  background: #eef1ff;
  border-color: #e2e7fc;
}
.success {
  color: #23654f;
  background: #eaf7f1;
  border-color: #daefe5;
}
.warning {
  color: #805116;
  background: #fff4e2;
  border-color: #f4e4c6;
}
.error {
  color: #942c42;
  background: #fff0f2;
  border-color: #f7dde2;
}
</style>

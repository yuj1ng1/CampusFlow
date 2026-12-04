<script setup lang="ts">
import { School } from '@element-plus/icons-vue'
</script>

<template>
  <span class="campus-mark" aria-hidden="true"><School class="icon" /></span>
</template>

<style scoped>
.campus-mark {
  display: inline-grid;
  place-items: center;
  width: 37px;
  height: 37px;
  flex: 0 0 auto;
  border-radius: 10px;
  color: white;
  background: var(--accent);
}
.campus-mark .icon {
  width: 23px;
  height: 23px;
}
</style>

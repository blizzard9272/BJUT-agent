<script setup>
import { computed } from 'vue'
const props=defineProps({route:String})
const links=[['#portal','通知更新'],['#portal/issues','异常处理'],['#portal/runs','更新记录'],['#portal/settings','连接设置']]
const active=computed(()=>props.route.split('?')[0])
</script>
<template>
  <div class="processing-subnav-wrap"><nav class="processing-subnav" aria-label="校园门户二级导航">
    <a v-for="[url,label] in links" :key="url" :href="url" :class="{active:active===url}" :aria-current="active===url?'page':undefined">{{ label }}</a>
  </nav></div>
</template>
<style scoped>
.processing-subnav-wrap{max-width:1160px;margin:auto;padding:26px 44px 0}
.processing-subnav{display:flex;gap:24px;align-items:center;border-bottom:1px solid var(--border);overflow-x:auto}
.processing-subnav a{padding:12px 0 15px;white-space:nowrap;color:var(--muted);border-bottom:2px solid transparent;min-height:48px;text-decoration:none}
.processing-subnav a:hover{color:var(--accent)}.processing-subnav a.active{border-color:var(--accent);color:var(--accent);font-weight:600}
@media(max-width:767px){.processing-subnav-wrap{padding:18px 18px 0}.processing-subnav{gap:22px}.processing-subnav a{font-size:13px}}
</style>

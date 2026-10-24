<script setup>
defineProps({ name: { type: String, required: true } })
</script>

<template>
  <svg class="icon" viewBox="0 0 24 24" aria-hidden="true">
    <use :href="`/assets/svg/icons.svg#${name}`" />
  </svg>
</template>

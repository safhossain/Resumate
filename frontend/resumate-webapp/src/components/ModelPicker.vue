<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import type { ModelInfo } from '../api/client'

const props = withDefaults(
  defineProps<{
    modelValue: string
    models: ModelInfo[]
    emptyLabel?: string
    disabled?: boolean
    size?: 'sm' | 'xs'
    accent?: 'blue' | 'teal'
    ariaLabel?: string
  }>(),
  {
    emptyLabel: undefined,
    disabled: false,
    size: 'sm',
    accent: 'blue',
    ariaLabel: 'Select model',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

interface ProviderMeta {
  id: string
  label: string
}

const PROVIDER_META: Record<string, ProviderMeta> = {
  claude: { id: 'claude', label: 'Anthropic' },
  openai: { id: 'openai', label: 'OpenAI' },
  gemini: { id: 'gemini', label: 'Google' },
  deepseek: { id: 'deepseek', label: 'DeepSeek' },
  xai: { id: 'xai', label: 'xAI' },
  kimi: { id: 'kimi', label: 'Moonshot' },
}

interface ProviderGroup {
  id: string
  label: string
  models: ModelInfo[]
}

function providerOf(key: string): string {
  const idx = key.indexOf('/')
  return idx >= 0 ? key.slice(0, idx) : 'other'
}

function shortModelName(key: string): string {
  const idx = key.indexOf('/')
  return idx >= 0 ? key.slice(idx + 1) : key
}

function providerLabel(id: string): string {
  return PROVIDER_META[id]?.label ?? (id.charAt(0).toUpperCase() + id.slice(1))
}

const providerGroups = computed<ProviderGroup[]>(() => {
  const map = new Map<string, ProviderGroup>()
  for (const m of props.models) {
    const id = providerOf(m.key)
    let group = map.get(id)
    if (!group) {
      group = { id, label: providerLabel(id), models: [] }
      map.set(id, group)
    }
    group.models.push(m)
  }
  return Array.from(map.values())
})

const selectedModel = computed<ModelInfo | null>(
  () => props.models.find((m) => m.key === props.modelValue) ?? null,
)

const selectedProvider = computed<string | null>(() =>
  props.modelValue ? providerOf(props.modelValue) : null,
)

const triggerTitle = computed(() => {
  if (!props.modelValue) return props.emptyLabel ?? ''
  const m = selectedModel.value
  return m ? `${m.key} (${m.tier})` : props.modelValue
})

/* ── dropdown & flyout state ─────────────────────────────────────── */
const open = ref(false)
const hoveredProvider = ref<string | null>(null)
const triggerEl = ref<HTMLButtonElement | null>(null)
const menuEl = ref<HTMLDivElement | null>(null)
const submenuEl = ref<HTMLDivElement | null>(null)

const menuStyle = ref<Record<string, string>>({})
const submenuStyle = ref<Record<string, string>>({})

const activeGroup = computed<ProviderGroup | null>(() =>
  hoveredProvider.value
    ? providerGroups.value.find((g) => g.id === hoveredProvider.value) ?? null
    : null,
)

let closeSubmenuTimer: ReturnType<typeof setTimeout> | null = null

function clearSubmenuTimer() {
  if (closeSubmenuTimer !== null) {
    clearTimeout(closeSubmenuTimer)
    closeSubmenuTimer = null
  }
}

function positionMenu() {
  const btn = triggerEl.value
  if (!btn) return
  const rect = btn.getBoundingClientRect()
  const vw = window.innerWidth
  const vh = window.innerHeight
  const minW = Math.max(rect.width, props.size === 'xs' ? 164 : 188)
  const estH = (providerGroups.value.length + (props.emptyLabel ? 1 : 0)) * 34 + 16

  let left = rect.left
  if (left + minW > vw - 8) left = Math.max(8, vw - minW - 8)

  const spaceBelow = vh - rect.bottom
  const top = spaceBelow >= estH || spaceBelow >= rect.top
    ? rect.bottom + 4
    : Math.max(8, rect.top - estH - 4)

  menuStyle.value = {
    position: 'fixed',
    top: `${Math.round(top)}px`,
    left: `${Math.round(left)}px`,
    minWidth: `${Math.round(minW)}px`,
  }
}

function positionSubmenu(rowEl: HTMLElement | null) {
  const menu = menuEl.value
  if (!menu) return
  const menuRect = menu.getBoundingClientRect()
  const rowRect = rowEl ? rowEl.getBoundingClientRect() : menuRect
  const vw = window.innerWidth
  const vh = window.innerHeight
  const subW = props.size === 'xs' ? 196 : 224
  const count = activeGroup.value?.models.length ?? 1
  const estH = count * 34 + 12

  // Open rightwards by default; flip leftwards only if it won't fit on screen.
  const openLeft = menuRect.right + 4 + subW > vw - 8 && menuRect.left - 4 - subW >= 8
  const left = openLeft ? menuRect.left - subW - 2 : menuRect.right + 2

  let top = rowRect.top - 4
  if (top + estH > vh - 8) top = Math.max(8, vh - estH - 8)

  submenuStyle.value = {
    position: 'fixed',
    top: `${Math.round(top)}px`,
    left: `${Math.round(left)}px`,
    minWidth: `${subW}px`,
  }
}

function toggleOpen() {
  if (props.disabled) return
  if (open.value) {
    close()
    return
  }
  open.value = true
  hoveredProvider.value = null
  positionMenu()
  void nextTick(() => positionMenu())
}

function close() {
  clearSubmenuTimer()
  open.value = false
  hoveredProvider.value = null
}

function onProviderEnter(providerId: string, e: MouseEvent | FocusEvent) {
  clearSubmenuTimer()
  hoveredProvider.value = providerId
  const row = e.currentTarget as HTMLElement | null
  void nextTick(() => positionSubmenu(row))
}

function scheduleCloseSubmenu() {
  clearSubmenuTimer()
  closeSubmenuTimer = setTimeout(() => {
    hoveredProvider.value = null
  }, 140)
}

function onEmptyEnter() {
  clearSubmenuTimer()
  hoveredProvider.value = null
}

function selectValue(val: string) {
  emit('update:modelValue', val)
  close()
  triggerEl.value?.focus()
}

function onDocumentMouseDown(e: MouseEvent) {
  if (!open.value) return
  const target = e.target as Node | null
  if (
    target &&
    (triggerEl.value?.contains(target) ||
      menuEl.value?.contains(target) ||
      submenuEl.value?.contains(target))
  ) {
    return
  }
  close()
}

function onDocumentKeyDown(e: KeyboardEvent) {
  if (!open.value) return
  if (e.key === 'Escape') {
    e.preventDefault()
    close()
    triggerEl.value?.focus()
  }
}

function onViewportChange() {
  if (open.value) close()
}

watch(open, (isOpen) => {
  if (isOpen) {
    document.addEventListener('mousedown', onDocumentMouseDown)
    document.addEventListener('keydown', onDocumentKeyDown)
    window.addEventListener('resize', onViewportChange)
    window.addEventListener('scroll', onViewportChange, true)
  } else {
    document.removeEventListener('mousedown', onDocumentMouseDown)
    document.removeEventListener('keydown', onDocumentKeyDown)
    window.removeEventListener('resize', onViewportChange)
    window.removeEventListener('scroll', onViewportChange, true)
  }
})

watch(
  () => props.disabled,
  (dis) => {
    if (dis && open.value) close()
  },
)

onUnmounted(() => {
  clearSubmenuTimer()
  document.removeEventListener('mousedown', onDocumentMouseDown)
  document.removeEventListener('keydown', onDocumentKeyDown)
  window.removeEventListener('resize', onViewportChange)
  window.removeEventListener('scroll', onViewportChange, true)
})

function tierClass(tier: string): string {
  if (tier === 'high') return 'text-amber-300/90 bg-amber-950/50 border-amber-800/50'
  if (tier === 'medium') return 'text-sky-300/90 bg-sky-950/50 border-sky-800/50'
  return 'text-emerald-300/90 bg-emerald-950/50 border-emerald-800/50'
}

const ringClass = computed(() =>
  props.accent === 'teal'
    ? 'focus-visible:ring-teal-500 focus:ring-teal-500'
    : 'focus-visible:ring-blue-500 focus:ring-blue-500',
)

const activeItemClass = computed(() =>
  props.accent === 'teal'
    ? 'bg-teal-950/50 text-teal-200'
    : 'bg-blue-950/50 text-blue-200',
)
</script>

<template>
  <button
    ref="triggerEl"
    type="button"
    :disabled="disabled"
    :aria-label="ariaLabel"
    :aria-expanded="open"
    aria-haspopup="listbox"
    :title="triggerTitle"
    class="inline-flex items-center justify-between gap-1.5 bg-gray-800 border border-gray-700 rounded text-left text-gray-200 transition-colors focus:outline-none focus:ring-1 disabled:cursor-not-allowed disabled:opacity-60 enabled:cursor-pointer enabled:hover:border-gray-600"
    :class="[
      ringClass,
      size === 'xs' ? 'w-full px-1.5 py-1 text-xs' : 'min-w-[176px] max-w-[240px] px-2 py-1 text-sm',
    ]"
    @click="toggleOpen"
  >
    <span class="flex items-center gap-1.5 min-w-0 flex-1">
      <!-- provider logo on trigger when a model is selected -->
      <span v-if="selectedProvider" class="shrink-0 flex items-center" aria-hidden="true">
        <!-- Anthropic -->
        <svg v-if="selectedProvider === 'claude'" class="size-3.5 text-[#D97757]" viewBox="0 0 24 24" fill="currentColor">
          <path d="M13.83 4h2.85L22 20h-2.9l-1.1-3.32h-4.78L12.1 20H9.2l4.63-16zm1.73 4.35-1.58 5.2h3.17l-1.59-5.2zM7.32 4h2.85L5.54 20H2.69L7.32 4z" />
        </svg>
        <!-- OpenAI -->
        <svg v-else-if="selectedProvider === 'openai'" class="size-3.5 text-gray-200" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 3.2a4.4 4.4 0 0 1 3.8 2.2l1.6 2.8a4.4 4.4 0 0 1 0 4.4l-1.6 2.8a4.4 4.4 0 0 1-3.8 2.2H8.8a4.4 4.4 0 0 1-3.8-2.2L3.4 12.6a4.4 4.4 0 0 1 0-4.4L5 5.4A4.4 4.4 0 0 1 8.8 3.2H12Z" />
          <path d="M9.5 8.5 12 7l2.5 1.5v3L12 13l-2.5-1.5v-3Z" />
        </svg>
        <!-- Google -->
        <svg v-else-if="selectedProvider === 'gemini'" class="size-3.5" viewBox="0 0 24 24">
          <path fill="#4285F4" d="M21.8 12.23c0-.68-.06-1.36-.18-2.02H12v3.83h5.5a4.7 4.7 0 0 1-2.04 3.08v2.56h3.3c1.93-1.78 3.04-4.4 3.04-7.45z" />
          <path fill="#34A853" d="M12 22c2.76 0 5.08-.91 6.77-2.47l-3.3-2.56c-.91.61-2.08.98-3.47.98-2.67 0-4.93-1.8-5.74-4.22H2.85v2.64A10.22 10.22 0 0 0 12 22z" />
          <path fill="#FBBC05" d="M6.26 13.73a6.13 6.13 0 0 1 0-3.46V7.63H2.85a10.22 10.22 0 0 0 0 8.74l3.41-2.64z" />
          <path fill="#EA4335" d="M12 6.05c1.5 0 2.85.52 3.91 1.53l2.93-2.93C17.07 2.99 14.76 2 12 2A10.22 10.22 0 0 0 2.85 7.63l3.41 2.64C7.07 7.85 9.33 6.05 12 6.05z" />
        </svg>
        <!-- DeepSeek -->
        <svg v-else-if="selectedProvider === 'deepseek'" class="size-3.5 text-[#5B7CFA]" viewBox="0 0 24 24" fill="currentColor">
          <path d="M19.5 7.5c-1.8-2.6-5.2-3.7-8.4-3-3.6.8-6.4 3.8-6.9 7.4-.5 3.8 1.9 7.4 5.7 8.4 3.4.9 7.1-.3 9.2-3.1.4-.5.2-1.2-.4-1.4-1.4-.4-2.5-1.4-2.9-2.8-.2-.6.3-1.2.9-1.1 1.4.2 2.8-.4 3.6-1.6.5-.8.2-1.9-.8-2.8zm-7.8 3.2a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4z" />
        </svg>
        <!-- xAI -->
        <svg v-else-if="selectedProvider === 'xai'" class="size-3.5 text-gray-200" viewBox="0 0 24 24" fill="currentColor">
          <path d="M3.6 3.5h3.3l5.3 7.1 5.6-7.1H21l-7.2 9.1 7.6 9.9h-3.3l-5.8-7.6-6 7.6H3l7.6-9.6-7-9.4z" />
        </svg>
        <!-- Moonshot / Kimi -->
        <svg v-else-if="selectedProvider === 'kimi'" class="size-3.5 text-indigo-300" viewBox="0 0 24 24" fill="currentColor">
          <path d="M19.8 14.5A8.2 8.2 0 0 1 9.5 4.2a8.5 8.5 0 1 0 10.3 10.3z" />
        </svg>
        <!-- Fallback -->
        <svg v-else class="size-3.5 text-gray-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="8" />
        </svg>
      </span>

      <span v-if="!modelValue" class="truncate text-gray-400">
        {{ emptyLabel || 'Select model' }}
      </span>
      <span v-else class="truncate">
        {{ shortModelName(modelValue) }}
      </span>
      <span
        v-if="size === 'sm' && selectedModel"
        class="shrink-0 text-[10px] text-gray-400"
      >({{ selectedModel.tier }})</span>
    </span>

    <svg
      aria-hidden="true"
      class="size-3.5 shrink-0 text-gray-400 transition-transform"
      :class="open ? 'rotate-180' : ''"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-linejoin="round"
    >
      <path d="m6 9 6 6 6-6" />
    </svg>
  </button>

  <Teleport to="body">
    <!-- primary provider dropdown -->
    <div
      v-if="open"
      ref="menuEl"
      role="listbox"
      :style="menuStyle"
      class="z-50 rounded-lg border border-gray-700 bg-gray-900 py-1 shadow-xl shadow-black/50"
      @mouseleave="scheduleCloseSubmenu"
      @mouseenter="clearSubmenuTimer"
    >
      <!-- optional empty / inherit item -->
      <template v-if="emptyLabel">
        <button
          type="button"
          role="option"
          :aria-selected="modelValue === ''"
          class="flex w-full items-center justify-between gap-2 px-2.5 py-1.5 text-left transition-colors cursor-pointer"
          :class="[
            size === 'xs' ? 'text-xs' : 'text-sm',
            modelValue === '' ? activeItemClass : 'text-gray-300 hover:bg-gray-800',
          ]"
          @mouseenter="onEmptyEnter"
          @click="selectValue('')"
        >
          <span class="truncate">{{ emptyLabel }}</span>
          <span v-if="modelValue === ''" class="text-[11px] shrink-0">✓</span>
        </button>
        <div class="my-1 border-t border-gray-800" />
      </template>

      <!-- providers: name, logo after text, rightward arrow -->
      <button
        v-for="group in providerGroups"
        :key="group.id"
        type="button"
        class="flex w-full items-center justify-between gap-2 px-2.5 py-1.5 text-left transition-colors cursor-pointer"
        :class="[
          size === 'xs' ? 'text-xs' : 'text-sm',
          hoveredProvider === group.id
            ? 'bg-gray-800 text-gray-100'
            : selectedProvider === group.id
              ? activeItemClass
              : 'text-gray-300 hover:bg-gray-800',
        ]"
        @mouseenter="onProviderEnter(group.id, $event)"
        @focus="onProviderEnter(group.id, $event)"
        @click="onProviderEnter(group.id, $event)"
      >
        <span class="flex items-center gap-2 min-w-0">
          <span class="truncate font-medium">{{ group.label }}</span>
          <!-- logo after provider text -->
          <span class="shrink-0 flex items-center" aria-hidden="true">
            <!-- Anthropic -->
            <svg v-if="group.id === 'claude'" class="size-3.5 text-[#D97757]" viewBox="0 0 24 24" fill="currentColor">
              <path d="M13.83 4h2.85L22 20h-2.9l-1.1-3.32h-4.78L12.1 20H9.2l4.63-16zm1.73 4.35-1.58 5.2h3.17l-1.59-5.2zM7.32 4h2.85L5.54 20H2.69L7.32 4z" />
            </svg>
            <!-- OpenAI -->
            <svg v-else-if="group.id === 'openai'" class="size-3.5 text-gray-200" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 3.2a4.4 4.4 0 0 1 3.8 2.2l1.6 2.8a4.4 4.4 0 0 1 0 4.4l-1.6 2.8a4.4 4.4 0 0 1-3.8 2.2H8.8a4.4 4.4 0 0 1-3.8-2.2L3.4 12.6a4.4 4.4 0 0 1 0-4.4L5 5.4A4.4 4.4 0 0 1 8.8 3.2H12Z" />
              <path d="M9.5 8.5 12 7l2.5 1.5v3L12 13l-2.5-1.5v-3Z" />
            </svg>
            <!-- Google -->
            <svg v-else-if="group.id === 'gemini'" class="size-3.5" viewBox="0 0 24 24">
              <path fill="#4285F4" d="M21.8 12.23c0-.68-.06-1.36-.18-2.02H12v3.83h5.5a4.7 4.7 0 0 1-2.04 3.08v2.56h3.3c1.93-1.78 3.04-4.4 3.04-7.45z" />
              <path fill="#34A853" d="M12 22c2.76 0 5.08-.91 6.77-2.47l-3.3-2.56c-.91.61-2.08.98-3.47.98-2.67 0-4.93-1.8-5.74-4.22H2.85v2.64A10.22 10.22 0 0 0 12 22z" />
              <path fill="#FBBC05" d="M6.26 13.73a6.13 6.13 0 0 1 0-3.46V7.63H2.85a10.22 10.22 0 0 0 0 8.74l3.41-2.64z" />
              <path fill="#EA4335" d="M12 6.05c1.5 0 2.85.52 3.91 1.53l2.93-2.93C17.07 2.99 14.76 2 12 2A10.22 10.22 0 0 0 2.85 7.63l3.41 2.64C7.07 7.85 9.33 6.05 12 6.05z" />
            </svg>
            <!-- DeepSeek -->
            <svg v-else-if="group.id === 'deepseek'" class="size-3.5 text-[#5B7CFA]" viewBox="0 0 24 24" fill="currentColor">
              <path d="M19.5 7.5c-1.8-2.6-5.2-3.7-8.4-3-3.6.8-6.4 3.8-6.9 7.4-.5 3.8 1.9 7.4 5.7 8.4 3.4.9 7.1-.3 9.2-3.1.4-.5.2-1.2-.4-1.4-1.4-.4-2.5-1.4-2.9-2.8-.2-.6.3-1.2.9-1.1 1.4.2 2.8-.4 3.6-1.6.5-.8.2-1.9-.8-2.8zm-7.8 3.2a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4z" />
            </svg>
            <!-- xAI -->
            <svg v-else-if="group.id === 'xai'" class="size-3.5 text-gray-200" viewBox="0 0 24 24" fill="currentColor">
              <path d="M3.6 3.5h3.3l5.3 7.1 5.6-7.1H21l-7.2 9.1 7.6 9.9h-3.3l-5.8-7.6-6 7.6H3l7.6-9.6-7-9.4z" />
            </svg>
            <!-- Moonshot / Kimi -->
            <svg v-else-if="group.id === 'kimi'" class="size-3.5 text-indigo-300" viewBox="0 0 24 24" fill="currentColor">
              <path d="M19.8 14.5A8.2 8.2 0 0 1 9.5 4.2a8.5 8.5 0 1 0 10.3 10.3z" />
            </svg>
            <!-- Fallback -->
            <svg v-else class="size-3.5 text-gray-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <circle cx="12" cy="12" r="8" />
            </svg>
          </span>
        </span>
        <svg aria-hidden="true" class="size-3.5 shrink-0 text-gray-500" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="m9 18 6-6-6-6" />
        </svg>
      </button>
    </div>

    <!-- secondary adjacent (rightwards) model dropdown -->
    <div
      v-if="open && activeGroup"
      ref="submenuEl"
      role="listbox"
      :aria-label="`${activeGroup.label} models`"
      :style="submenuStyle"
      class="z-50 rounded-lg border border-gray-700 bg-gray-900 py-1 shadow-xl shadow-black/50"
      @mouseenter="clearSubmenuTimer"
      @mouseleave="scheduleCloseSubmenu"
    >
      <button
        v-for="m in activeGroup.models"
        :key="m.key"
        type="button"
        role="option"
        :aria-selected="modelValue === m.key"
        class="flex w-full items-center justify-between gap-2 px-2.5 py-1.5 text-left transition-colors cursor-pointer"
        :class="[
          size === 'xs' ? 'text-xs' : 'text-sm',
          modelValue === m.key ? activeItemClass : 'text-gray-200 hover:bg-gray-800',
        ]"
        @click="selectValue(m.key)"
      >
        <span class="truncate">{{ shortModelName(m.key) }}</span>
        <span class="flex items-center gap-1.5 shrink-0">
          <span
            class="rounded border px-1 py-0 text-[10px] leading-tight"
            :class="tierClass(m.tier)"
          >{{ m.tier }}</span>
          <span v-if="modelValue === m.key" class="text-[11px]">✓</span>
        </span>
      </button>
    </div>
  </Teleport>
</template>

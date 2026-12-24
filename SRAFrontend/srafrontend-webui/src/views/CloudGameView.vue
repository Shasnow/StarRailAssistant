<template>
  <div class="cloud-page">
    <el-alert v-if="isDemo" :title="t('cloudGame.demoUnavailable')" type="info" :closable="false" />
    <el-alert v-else-if="modeError" type="error" :title="modeError" :closable="false">
      <el-button size="small" @click="loadCloudMode">{{ t('common.retry') }}</el-button>
    </el-alert>
    <el-alert v-else-if="cloudDirect === false" type="info" :title="t('cloudGame.enableHint')" :closable="false" />
    <el-skeleton v-else-if="cloudDirect !== true" :rows="4" animated />

    <div v-else class="cloud-layout">
      <PanelCard :title="t('cloudGame.accountsTitle')">
        <div class="account-create">
          <el-input
            v-model="accountName"
            :placeholder="t('cloudGame.accountName')"
            maxlength="64"
            @keyup.enter="createAccount"
          />
          <el-button :disabled="!accountName.trim() || !!busy" :loading="busy === 'create'" @click="createAccount">
            {{ t('cloudGame.create') }}
          </el-button>
        </div>

        <el-alert v-if="accountError" class="account-error" :title="accountError" type="error" :closable="false" />
        <el-skeleton v-else-if="accountLoading" :rows="3" animated />
        <el-empty v-else-if="accounts.length === 0" :description="t('cloudGame.noAccounts')" :image-size="64" />

        <div v-else class="account-list" role="list">
          <div
            v-for="account in accounts"
            :key="account.id"
            class="account-row"
            :class="{ selected: account.id === selectedId }"
            role="listitem"
          >
            <button
              class="account-choice"
              type="button"
              :aria-pressed="account.id === selectedId"
              :disabled="!!busy || account.corrupt"
              @click="selectAccount(account.id)"
            >
              <span class="account-name">{{ account.name }}</span>
              <span class="account-meta">
                <span v-if="account.has_cookie">{{ t('cloudGame.savedCookie') }}</span>
                <span v-if="account.has_password">{{ t('cloudGame.savedPassword') }}</span>
                <span v-if="!account.has_cookie && !account.has_password">{{ t('cloudGame.noCredentials') }}</span>
              </span>
            </button>
            <div class="account-actions">
              <el-button text size="small" :disabled="!!busy" @click="renameAccount(account)">
                {{ t('cloudGame.rename') }}
              </el-button>
              <el-button text size="small" :disabled="!!busy" @click="resetFingerprint(account)">
                {{ t('cloudGame.resetFingerprint') }}
              </el-button>
              <el-button text size="small" type="danger" :disabled="!!busy" @click="deleteAccount(account)">
                {{ t('cloudGame.delete') }}
              </el-button>
            </div>
          </div>
        </div>
        <div v-if="selectedAccount && !selectedAccount.corrupt" class="queue-preference">
          <el-switch
            :model-value="selectedAccount.prefer_coin_queue ?? false"
            :active-text="t('cloudGame.preferCoinQueue')"
            :aria-label="t('cloudGame.preferCoinQueue')"
            :disabled="!!busy"
            :loading="busy === 'queue'"
            @update:model-value="setQueuePreference($event === true)"
          />
          <p>{{ t('cloudGame.coinQueueHint') }}</p>
        </div>
      </PanelCard>

      <PanelCard :title="t('cloudGame.connectionTitle')">
        <div class="connection-state" :class="{ connected: status?.connected }">
          <span class="state-indicator" aria-hidden="true" />
          <strong>{{ statusLabel }}</strong>
        </div>
        <p v-if="status?.login?.message" class="status-message">{{ status.login.message }}</p>
        <p v-if="statusError" class="status-error" role="alert">{{ statusError }}</p>

        <div class="connection-actions">
          <el-button
            type="primary"
            :disabled="!selectedId || !!busy"
            :loading="busy === 'login'"
            @click="connect"
          >
            {{ t('cloudGame.connect') }}
          </el-button>
          <el-button :disabled="!status?.connected && !status?.login || !!busy" @click="disconnect">
            {{ t('cloudGame.disconnect') }}
          </el-button>
        </div>

        <template v-if="selectedAccount">
          <el-divider />
          <div class="credentials-form">
            <el-input v-model="loginAccount" :placeholder="t('cloudGame.loginAccount')" autocomplete="username" />
            <el-input
              v-model="password"
              type="password"
              show-password
              :placeholder="t('cloudGame.password')"
              autocomplete="current-password"
              @keyup.enter="passwordLogin"
            />
            <el-button
              :disabled="!loginAccount.trim() || !password || !!busy"
              :loading="busy === 'password'"
              @click="passwordLogin"
            >
              {{ t('cloudGame.passwordLogin') }}
            </el-button>
          </div>

        </template>

        <div v-if="status?.login?.challenge?.type === 'captcha'" class="challenge-box">
          <span>{{ t('cloudGame.captchaNeeded') }}</span>
          <el-button link type="primary" @click="openCaptcha">{{ t('cloudGame.openCaptcha') }}</el-button>
        </div>
        <div v-else-if="status?.login?.challenge?.type === 'sms'" class="challenge-box sms-form">
          <span>{{ t('cloudGame.smsNeeded', [status?.login?.challenge?.mobile || '']) }}</span>
          <el-input
            v-model="smsCode"
            inputmode="numeric"
            :placeholder="t('cloudGame.smsCode')"
            @keyup.enter="submitSms"
          />
          <el-button type="primary" :disabled="!smsCode.trim() || !!busy" :loading="busy === 'sms'" @click="submitSms">
            {{ t('cloudGame.submitSms') }}
          </el-button>
        </div>
        <div class="wallet-section">
          <el-divider />
          <div class="wallet-heading">
            <strong>{{ t('cloudGame.walletTitle') }}</strong>
            <el-button link :disabled="!!busy" :loading="busy === 'wallet'" @click="refreshWallet">
              {{ t('cloudGame.walletRefresh') }}
            </el-button>
          </div>
          <el-alert v-if="walletError" :title="walletError" type="error" :closable="false" />
          <div v-if="wallet" class="wallet-summary">
            <span>{{ t('cloudGame.walletRemainingMinutes', [wallet.summary.remaining_minutes]) }}</span>
            <span>{{ t('cloudGame.walletFreeMinutes', [wallet.summary.free_time_minutes]) }}</span>
            <span>{{ t('cloudGame.walletCoinMinutes', [wallet.summary.coin_minutes]) }}</span>
            <span>{{ t('cloudGame.walletPlayCardSeconds', [wallet.summary.play_card_remaining_sec]) }}</span>
          </div>
        </div>
      </PanelCard>

      <LiveViewCard class="live-panel" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import {
  beginCloudLogin,
  createCloudAccount,
  deleteCloudAccount,
  disconnectCloudGame,
  fetchCloudAccounts,
  fetchCloudGameStatus,
  fetchCloudGameWallet,
  renameCloudAccount,
  resetCloudFingerprint,
  selectCloudAccount,
  setCloudQueuePreference,
  submitCloudSms,
  type CloudGameAccount,
  type CloudGameStatus,
  type CloudGameWallet,
  type CloudLoginRequest,
} from '@/api/cloudgame'
import { fetchSettings } from '@/api/settings'
import LiveViewCard from '@/components/LiveViewCard.vue'
import PanelCard from '@/components/PanelCard.vue'

const { t } = useI18n()
const isDemo = __IS_DEMO__
const cloudDirect = ref<boolean>()
const modeError = ref('')
const accounts = ref<CloudGameAccount[]>([])
const selectedId = ref<string | null>(null)
const accountName = ref('')
const loginAccount = ref('')
const password = ref('')
const smsCode = ref('')
const status = ref<CloudGameStatus | null>(null)
const wallet = ref<CloudGameWallet | null>(null)
const walletError = ref('')
const accountLoading = ref(true)
const accountError = ref('')
const statusError = ref('')
const busy = ref('')
const selectedAccount = computed(() => accounts.value.find((account) => account.id === selectedId.value) ?? null)

const statusLabel = computed(() => {
  if (status.value?.connected) return t('cloudGame.connected')
  const state = status.value?.login?.state
  if (state === 'waiting_captcha') return t('cloudGame.waitingCaptcha')
  if (state === 'waiting_sms') return t('cloudGame.waitingSms')
  if (state === 'failed' || state === 'cancelled') return t('cloudGame.failed')
  if (state) return t('cloudGame.connecting')
  return t('cloudGame.disconnected')
})

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

async function loadAccounts() {
  accountLoading.value = true
  try {
    const result = await fetchCloudAccounts()
    accounts.value = result.accounts
    if (selectedId.value !== result.selected_id) {
      wallet.value = null
      walletError.value = ''
    }
    selectedId.value = result.selected_id
    accountError.value = ''
  } catch (error) {
    accountError.value = errorText(error)
  } finally {
    accountLoading.value = false
  }
}

let refreshingStatus = false
async function refreshStatus() {
  if (isDemo || refreshingStatus) return
  refreshingStatus = true
  try {
    status.value = await fetchCloudGameStatus()
    statusError.value = ''
  } catch (error) {
    statusError.value = errorText(error)
  } finally {
    refreshingStatus = false
  }
}

async function refreshWallet() {
  busy.value = 'wallet'
  try {
    wallet.value = await fetchCloudGameWallet()
    walletError.value = ''
  } catch (error) {
    wallet.value = null
    walletError.value = errorText(error)
  } finally {
    busy.value = ''
  }
}

async function perform(
  key: string,
  action: () => Promise<unknown>,
  success?: string,
  reload = true,
): Promise<boolean> {
  busy.value = key
  try {
    await action()
    if (reload) await loadAccounts()
    await refreshStatus()
    if (success) ElMessage.success(success)
    return true
  } catch (error) {
    ElMessage.error(errorText(error))
    return false
  } finally {
    busy.value = ''
  }
}

async function createAccount() {
  const name = accountName.value.trim()
  if (!name) return
  if (await perform('create', () => createCloudAccount(name), t('cloudGame.updated'))) {
    accountName.value = ''
  }
}
async function selectAccount(id: string) {
  if (id === selectedId.value) return
  await perform('select', () => selectCloudAccount(id), t('cloudGame.updated'))
}

async function setQueuePreference(enabled: boolean) {
  const account = selectedAccount.value
  if (!account) return
  await perform('queue', async () => {
    const updated = await setCloudQueuePreference(account.id, enabled)
    account.prefer_coin_queue = updated.prefer_coin_queue
  }, t('cloudGame.updated'), false)
}

async function renameAccount(account: CloudGameAccount) {
  const name = window.prompt(t('cloudGame.renamePrompt'), account.name)?.trim()
  if (!name || name === account.name) return
  await perform('rename', () => renameCloudAccount(account.id, name), t('cloudGame.updated'))
}

async function resetFingerprint(account: CloudGameAccount) {
  if (!window.confirm(t('cloudGame.resetConfirm', [account.name]))) return
  await perform('fingerprint', () => resetCloudFingerprint(account.id), t('cloudGame.updated'))
}

async function deleteAccount(account: CloudGameAccount) {
  if (!window.confirm(t('cloudGame.deleteConfirm', [account.name]))) return
  await perform('delete', () => deleteCloudAccount(account.id), t('cloudGame.updated'))
}

async function startLogin(key: string, request: CloudLoginRequest): Promise<boolean> {
  let started = false
  const succeeded = await perform(key, async () => {
    let result = await beginCloudLogin(request)
    if ('confirmation_required' in result) {
      if (!window.confirm(t('cloudGame.replaceLoginConfirm'))) return
      result = await beginCloudLogin({ ...request, replace_existing: true })
    }
    if ('confirmation_required' in result) throw new Error(t('cloudGame.failed'))
    started = true
  }, undefined, false)
  return succeeded && started
}

async function connect() {
  if (!selectedId.value) return
  await startLogin('login', { account_id: selectedId.value })
}

async function passwordLogin() {
  if (!selectedId.value || !loginAccount.value.trim() || !password.value) return
  const started = await startLogin('password', {
    account_id: selectedId.value,
    account: loginAccount.value.trim(),
    password: password.value,
    force_password: true,
  })
  if (started) password.value = ''
}


async function disconnect() {
  await perform('disconnect', disconnectCloudGame, undefined, false)
  smsCode.value = ''
}

async function submitSms() {
  const attempt = status.value?.login
  if (!attempt || !smsCode.value.trim()) return
  if (await perform('sms', () => submitCloudSms(attempt.id, smsCode.value.trim()), undefined, false)) {
    smsCode.value = ''
  }
}

function openCaptcha() {
  const url = status.value?.login?.challenge?.url
  if (url) window.open(url, '_blank', 'noopener,noreferrer')
}

let statusTimer: number | undefined
let cloudDataStarted = false

function stopCloudData() {
  if (statusTimer === undefined) return
  window.clearInterval(statusTimer)
  statusTimer = undefined
}

function startCloudData() {
  if (cloudDataStarted) return
  cloudDataStarted = true
  void loadAccounts()
  void refreshStatus()
  statusTimer = window.setInterval(() => void refreshStatus(), 2000)
}

async function loadCloudMode() {
  modeError.value = ''
  try {
    const settings = await fetchSettings()
    const enabled = settings.general?.['cloudGame.direct'] === true
    cloudDirect.value = enabled
    if (enabled) startCloudData()
    else stopCloudData()
  } catch (error) {
    cloudDirect.value = undefined
    stopCloudData()
    modeError.value = errorText(error)
  }
}

onMounted(() => {
  if (isDemo) return
  void loadCloudMode()
})

onScopeDispose(stopCloudData)
</script>

<style scoped>
.cloud-page {
  width: min(100% - 2rem, 1400px);
  margin: 76px auto 2rem;
}

.cloud-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  align-items: start;
  gap: 1rem;
}

.account-create,
.connection-actions,
.account-actions,
.challenge-box,
.wallet-summary {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.queue-preference {
  margin-top: 1rem;
}

.queue-preference p {
  margin: 0;
  color: var(--el-text-color-regular);
  font-size: 0.875rem;
}

.wallet-summary {
  flex-wrap: wrap;
}

.wallet-section {
  margin-top: 0.75rem;
}

.wallet-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.account-create {
  margin-bottom: 1rem;
}

.account-create .el-input {
  min-width: 8rem;
}
.account-error {
  margin-bottom: 0.75rem;
}

.account-list {
  display: grid;
  gap: 0.5rem;
}

.account-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.6rem 0.75rem;
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
}

.account-row.selected {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}

.account-choice {
  display: grid;
  gap: 0.25rem;
  min-width: 0;
  flex: 1;
  padding: 0;
  border: 0;
  color: inherit;
  text-align: left;
  background: transparent;
  cursor: pointer;
}

.account-choice:disabled {
  cursor: default;
}

.account-name {
  overflow: hidden;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.account-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem 0.75rem;
  color: var(--el-text-color-secondary);
  font-size: 0.8rem;
}

.account-actions {
  flex-wrap: wrap;
  justify-content: flex-end;
}

.connection-state {
  display: flex;
  align-items: center;
  gap: 0.55rem;
}

.state-indicator {
  width: 0.65rem;
  height: 0.65rem;
  border-radius: 50%;
  background: var(--el-color-info);
}

.connection-state.connected .state-indicator {
  background: var(--el-color-success);
}

.status-message,
.status-error {
  margin: 0.65rem 0 0;
  color: var(--el-text-color-secondary);
  font-size: 0.875rem;
}

.status-error {
  color: var(--el-color-danger);
}

.connection-actions {
  margin-top: 1rem;
}

.credentials-form {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto;
  gap: 0.5rem;
}


.challenge-box {
  flex-wrap: wrap;
  margin-top: 1rem;
  padding: 0.75rem;
  border-radius: 8px;
  background: var(--el-fill-color-light);
}

.sms-form .el-input {
  max-width: 12rem;
}

.live-panel {
  grid-column: 1 / -1;
}

@media (max-width: 960px) {
  .cloud-layout {
    grid-template-columns: minmax(0, 1fr);
  }

  .live-panel {
    grid-column: auto;
  }
}

@media (max-width: 600px) {
  .account-create,
  .account-row {
    align-items: stretch;
    flex-direction: column;
  }

  .account-actions {
    justify-content: flex-start;
  }

  .credentials-form {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>

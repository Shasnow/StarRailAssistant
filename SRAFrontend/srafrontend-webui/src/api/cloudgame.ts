import { request } from './http'


export interface CloudGameAccount {
  id: string
  name: string
  selected: boolean
  has_cookie: boolean
  has_password: boolean
  prefer_coin_queue?: boolean
  corrupt?: boolean
}

export interface CloudGameAccounts {
  accounts: CloudGameAccount[]
  selected_id: string | null
}

export interface CloudGameChallenge {
  type: 'captcha' | 'sms'
  url?: string
  mobile?: string
  methods?: number[]
}

export interface CloudGameLogin {
  id: string
  account_id: string
  state: string
  message: string
  challenge: CloudGameChallenge | null
}
export interface CloudLoginConfirmationRequired {
  confirmation_required: true
}

export type CloudLoginStartResult = CloudGameLogin | CloudLoginConfirmationRequired


export interface CloudGameStatus {
  account_id: string | null
  connected: boolean
  running: boolean
  login: CloudGameLogin | null
}

export interface CloudGameWallet {
  summary: {
    coin_minutes: number
    free_time_minutes: number
    play_card_remaining_sec: number
    remaining_minutes: number
  }
  data: Record<string, unknown>
}

export interface CloudLoginRequest {
  account_id?: string | null
  account?: string
  password?: string
  force_password?: boolean
  replace_existing?: boolean
}

export async function fetchCloudAccounts(signal?: AbortSignal): Promise<CloudGameAccounts> {
  return request<CloudGameAccounts>({ url: '/cloudgame/accounts', method: 'get', signal })
}

export async function createCloudAccount(name: string): Promise<CloudGameAccount> {
  return request<CloudGameAccount>({ url: '/cloudgame/accounts', method: 'post', data: { name } })
}

export async function renameCloudAccount(id: string, name: string): Promise<CloudGameAccount> {
  return request<CloudGameAccount>({
    url: `/cloudgame/accounts/${encodeURIComponent(id)}`,
    method: 'put',
    data: { name },
  })
}

export async function setCloudQueuePreference(id: string, enabled: boolean): Promise<CloudGameAccount> {
  return request<CloudGameAccount>({
    url: `/cloudgame/accounts/${encodeURIComponent(id)}/profile`,
    method: 'put',
    data: { prefer_coin_queue: enabled },
  })
}

export async function selectCloudAccount(id: string): Promise<CloudGameAccount[]> {
  return request<CloudGameAccount[]>({
    url: `/cloudgame/accounts/${encodeURIComponent(id)}/select`,
    method: 'post',
  })
}

export async function deleteCloudAccount(id: string): Promise<CloudGameAccount[]> {
  return request<CloudGameAccount[]>({ url: `/cloudgame/accounts/${encodeURIComponent(id)}`, method: 'delete' })
}

export async function resetCloudFingerprint(id: string): Promise<CloudGameAccount> {
  return request<CloudGameAccount>({
    url: `/cloudgame/accounts/${encodeURIComponent(id)}/fingerprint/reset`,
    method: 'post',
  })
}


export async function fetchCloudGameStatus(signal?: AbortSignal): Promise<CloudGameStatus> {
  return request<CloudGameStatus>({ url: '/cloudgame/status', method: 'get', signal })
}

export async function fetchCloudGameWallet(): Promise<CloudGameWallet> {
  return request<CloudGameWallet>({ url: '/cloudgame/wallet', method: 'get' })
}

export async function beginCloudLogin(data: CloudLoginRequest): Promise<CloudLoginStartResult> {
  return request<CloudLoginStartResult>({ url: '/cloudgame/login', method: 'post', data })
}

export async function submitCloudSms(attemptId: string, code: string): Promise<boolean> {
  return request<boolean>({
    url: '/cloudgame/sms',
    method: 'post',
    data: { attempt_id: attemptId, code },
  })
}

export async function disconnectCloudGame(): Promise<void> {
  await request<void>({ url: '/cloudgame/login/cancel', method: 'post' })
}

import { readWorkspaceAccess } from './app/workspaceAccess'
import './app/coverMotion'
import './app/recoverStaleAssets'

const params = new URLSearchParams(window.location.search)
const requested = params.get('next') ?? ''
const destination = /^\/(portfolio|watchlist|strategy|transactions|portfolio-assistant)$/.test(requested)
  ? requested : '/portfolio'
const authLinks = document.querySelectorAll<HTMLAnchorElement>('[data-auth]')
const workspaceLinks = document.querySelectorAll<HTMLAnchorElement>('[data-workspace]')
const status = document.querySelector('#cover-form-status')!
const dialog = document.querySelector('#cover-dialog')!

let member = false
let formPending = false
let closeForm: (() => void) | undefined

async function showForm(mode: 'account' | 'register') {
  if (member || formPending || closeForm) return
  formPending = true
  status.textContent = '正在加载表单…'
  try {
    const { mountWorkspaceLogin } = await import('./components/mountWorkspaceLogin')
    if (!member) {
      closeForm = mountWorkspaceLogin(dialog, mode, () => {
        closeForm?.()
        closeForm = undefined
      }, () => window.location.replace(destination))
    }
    status.textContent = ''
  } catch {
    status.textContent = '表单暂时无法加载，请重新点击登录或注册。'
  } finally {
    formPending = false
  }
}

for (const link of workspaceLinks) link.href = destination
for (const link of authLinks) {
  const mode = link.dataset.auth === 'register' ? 'register' : 'account'
  if (destination !== '/portfolio') {
    const url = new URL(link.href)
    url.searchParams.set('next', destination)
    link.href = url.href
  }
  link.addEventListener('click', (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    void showForm(mode)
  })
}

async function checkAccess() {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 5000)
  const access = await readWorkspaceAccess(controller.signal)
  window.clearTimeout(timeout)
  if (access.status === 'error') return
  member = access.status === 'member'
  for (const link of authLinks) link.hidden = member
  for (const link of workspaceLinks) link.hidden = !member
  if (member) {
    closeForm?.()
    closeForm = undefined
  }
}

window.addEventListener('pageshow', (event) => {
  if (event.persisted) void checkAccess()
})

void checkAccess()
const action = params.get('action')
if (action === 'login' || action === 'register') void showForm(action === 'login' ? 'account' : 'register')

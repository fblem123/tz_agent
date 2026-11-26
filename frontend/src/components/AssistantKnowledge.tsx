import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Drawer, Empty, Input, Popconfirm, Space } from 'antd'
import { FileAddOutlined, FileTextOutlined } from '@ant-design/icons'
import { apiErrorMessage, knowledgeApi } from '../api/client'
import type { KnowledgeDocumentInput, KnowledgeDocumentSummary } from '../api/types'

const emptyDocument: KnowledgeDocumentInput = { title: '', filename: '', content: '' }
const maxChars = 64_000

export default function AssistantKnowledge({ onClose }: { onClose: () => void }) {
  const [documents, setDocuments] = useState<KnowledgeDocumentSummary[]>([])
  const [editing, setEditing] = useState<string | null>(null)
  const [form, setForm] = useState(emptyDocument)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const picker = useRef<HTMLInputElement>(null)
  const detailRequest = useRef<AbortController | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    void knowledgeApi.list(controller.signal).then(
      ({ data }) => { if (!controller.signal.aborted) setDocuments(data) },
      (err) => { if (!controller.signal.aborted) setError(apiErrorMessage(err, '无法读取资料库。')) },
    ).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => {
      controller.abort()
      detailRequest.current?.abort()
    }
  }, [])

  function reset() {
    detailRequest.current?.abort()
    setEditing(null)
    setForm(emptyDocument)
    setError('')
  }

  async function importFile(file: File) {
    setError('')
    setBusy(true)
    try {
      if (file.size > maxChars * 4 || !/\.(txt|md|markdown)$/i.test(file.name)) {
        throw new Error('请选择不超过 64,000 字符的 UTF-8 Markdown 或纯文本资料。')
      }
      const content = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
      if (content.length > maxChars) throw new Error('资料超过 64,000 字符。')
      setEditing(null)
      setForm({ title: file.name.replace(/\.[^.]+$/, '').slice(0, 160), filename: file.name, content })
    } catch (err) {
      setError(err instanceof TypeError ? '无法按 UTF-8 读取文件。'
        : err instanceof Error ? err.message : '文件读取失败。')
    } finally {
      setBusy(false)
    }
  }

  async function open(id: string) {
    detailRequest.current?.abort()
    const controller = new AbortController()
    detailRequest.current = controller
    setBusy(true)
    setError('')
    try {
      const { data } = await knowledgeApi.get(id, controller.signal)
      if (controller.signal.aborted) return
      setEditing(id)
      setForm({ title: data.title, filename: data.filename, content: data.content })
    } catch (err) {
      if (!controller.signal.aborted) setError(apiErrorMessage(err, '无法读取资料。'))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function save() {
    setBusy(true)
    setError('')
    try {
      const { data } = editing ? await knowledgeApi.update(editing, form) : await knowledgeApi.create(form)
      setDocuments((existing) => [data, ...existing.filter(({ id }) => id !== data.id)])
      setEditing(data.id)
    } catch (err) {
      setError(apiErrorMessage(err, '保存资料失败。'))
    } finally {
      setBusy(false)
    }
  }

  async function remove(id: string) {
    setBusy(true)
    setError('')
    try {
      await knowledgeApi.remove(id)
      setDocuments((existing) => existing.filter((doc) => doc.id !== id))
      if (editing === id) reset()
    } catch (err) {
      setError(apiErrorMessage(err, '删除资料失败。'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Drawer open title="资料库" width="min(580px, 100vw)" onClose={onClose}>
      <section className="assistant-documents">
        <Space wrap>
          <Button icon={<FileAddOutlined />} onClick={() => picker.current?.click()} disabled={busy || loading}>导入文件</Button>
          <Button onClick={reset} disabled={busy || loading}>新建资料</Button>
        </Space>
        <input ref={picker} type="file" accept=".txt,.md,.markdown" aria-label="选择资料文件" hidden
          onChange={(event) => {
            const file = event.target.files?.[0]
            event.target.value = ''
            if (file) void importFile(file)
          }} />
        {error && <Alert type="error" showIcon message={error} />}
        {loading && <p>正在读取资料…</p>}
        {!loading && documents.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无资料" />}
        <ul className="assistant-document-list">
          {documents.map((doc) => <li key={doc.id}>
            <Button type="text" icon={<FileTextOutlined />} disabled={busy} aria-current={editing === doc.id ? 'true' : undefined}
              title={doc.filename} aria-label={doc.title} onClick={() => void open(doc.id)}>{doc.title}</Button>
            <Popconfirm title="删除资料？" description="删除后，这份资料不会再参与检索。"
              okText="删除" cancelText="取消" onConfirm={() => remove(doc.id)} disabled={busy}>
              <Button type="text" danger disabled={busy} aria-label={`删除 ${doc.title}`}>删除</Button>
            </Popconfirm>
          </li>)}
        </ul>
        <form className="assistant-document-form" onSubmit={(event) => { event.preventDefault(); void save() }}>
          <label>标题<Input maxLength={160} value={form.title} disabled={busy}
            onChange={(event) => setForm({ ...form, title: event.target.value })} /></label>
          <label>文件名<Input maxLength={160} placeholder="例如 策略笔记.md" value={form.filename} disabled={busy}
            onChange={(event) => setForm({ ...form, filename: event.target.value })} /></label>
          <label>正文<Input.TextArea rows={9} maxLength={maxChars} value={form.content} disabled={busy}
            placeholder="粘贴 Markdown 或纯文本"
            onChange={(event) => setForm({ ...form, content: event.target.value })} /></label>
          <Button type="primary" htmlType="submit" loading={busy}
            disabled={loading || !form.title.trim() || !form.filename.trim() || !form.content.trim()}>
            {editing ? '保存修改' : '保存资料'}
          </Button>
        </form>
      </section>
    </Drawer>
  )
}

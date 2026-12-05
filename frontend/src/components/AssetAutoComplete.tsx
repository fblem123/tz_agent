import type { Amount, AssetType } from '../api/types'
import React, { useEffect, useState, useRef } from 'react'
import { AutoComplete, Spin } from 'antd'
import { watchApi, marketApi } from '../api/client'

/**
 * 智能证券/基金代码与简称联想搜索输入框
 * 兼容 Ant Design Form.Item 受控 value / onChange，同时在选中或失焦时回调完整标的信息
 */
interface AssetOption {
  value: string
  rawName: string
  label: React.ReactNode
}

interface AssetAutoCompleteProps {
  value?: string
  onChange?: (value: string) => void
  assetType?: AssetType
  disabled?: boolean
  placeholder?: string
  onSelectAsset?: (asset: { code: string; name: string; price?: Amount }) => void
}

export default function AssetAutoComplete({
  value,
  onChange,
  assetType = 'stock',
  disabled = false,
  placeholder,
  onSelectAsset,
}: AssetAutoCompleteProps) {
  const [options, setOptions] = useState<AssetOption[]>([])
  const [fetching, setFetching] = useState(false)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const searchSeqRef = useRef(0)
  const quoteSeqRef = useRef(0)
  const latestTypeRef = useRef<AssetType>(assetType)
  const latestValueRef = useRef(value || '')
  const mountedRef = useRef(true)

  latestTypeRef.current = assetType
  latestValueRef.current = (value || '').trim()

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (timerRef.current) clearTimeout(timerRef.current)
      searchSeqRef.current += 1
      quoteSeqRef.current += 1
    }
  }, [])

  useEffect(() => {
    if (timerRef.current) clearTimeout(timerRef.current)
    searchSeqRef.current += 1
    quoteSeqRef.current += 1
    setOptions([])
    setFetching(false)
  }, [assetType])

  const triggerSearch = (kw: string) => {
    if (timerRef.current) clearTimeout(timerRef.current)
    const seq = ++searchSeqRef.current
    const reqType = assetType
    const q = (kw || '').trim()
    if (!q) {
      setOptions([])
      setFetching(false)
      return
    }
    timerRef.current = setTimeout(async () => {
      if (!mountedRef.current || seq !== searchSeqRef.current || reqType !== latestTypeRef.current) return
      setFetching(true)
      try {
        const res = await watchApi.search(q, reqType)
        if (!mountedRef.current || seq !== searchSeqRef.current || reqType !== latestTypeRef.current) return
        const list = res.data || []
        setOptions(
          list.map((item) => ({
            value: item.code,
            rawName: item.name,
            label: (
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <span style={{ fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {item.name}
                </span>
                <span className="code-chip">{item.code}</span>
              </div>
            ),
          }))
        )
      } catch {
        if (mountedRef.current && seq === searchSeqRef.current) {
          setOptions([])
        }
      } finally {
        if (mountedRef.current && seq === searchSeqRef.current) {
          setFetching(false)
        }
      }
    }, 240)
  }

  const enrichQuote = async (code: string, fallbackName = '') => {
    const trimmed = code.trim()
    if (!trimmed || !onSelectAsset) return
    const seq = ++quoteSeqRef.current
    const reqType = assetType
    try {
      const res = reqType === 'fund' ? await marketApi.fund(trimmed) : await marketApi.stock(trimmed)
      if (!mountedRef.current || seq !== quoteSeqRef.current || reqType !== latestTypeRef.current) return
      if (latestValueRef.current && latestValueRef.current.toLowerCase() !== trimmed.toLowerCase()) return
      const info = res.data || {}
      const price = reqType === 'fund' ? (info.nav ?? info.est_nav) : info.price
      onSelectAsset({
        code: info.code || trimmed,
        name: info.name || fallbackName,
        price,
      })
    } catch {
      if (!mountedRef.current || seq !== quoteSeqRef.current || reqType !== latestTypeRef.current) return
      if (latestValueRef.current && latestValueRef.current.toLowerCase() !== trimmed.toLowerCase()) return
      if (fallbackName) {
        onSelectAsset({ code: trimmed, name: fallbackName, price: undefined })
      }
    }
  }

  return (
    <AutoComplete<string, AssetOption>
      value={value}
      disabled={disabled}
      options={options}
      onSearch={triggerSearch}
      onChange={(val) => {
        latestValueRef.current = (val || '').trim()
        quoteSeqRef.current += 1
        onChange?.(val)
      }}
      onSelect={(val, option) => {
        latestValueRef.current = (val || '').trim()
        onChange?.(val)
        void enrichQuote(val, option?.rawName)
      }}
      onBlur={() => {
        const cur = (value || '').trim()
        if (cur.length >= 6) {
          void enrichQuote(cur)
        }
      }}
      placeholder={
        placeholder ||
        (assetType === 'fund' ? '输入基金简称或代码，如 沪深300 / 000001' : '输入简称、拼音或代码，如 招行 / 600036')
      }
      notFoundContent={fetching ? <Spin size="small" /> : null}
      style={{ width: '100%' }}
    />
  )
}

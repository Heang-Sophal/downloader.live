import { useState, useEffect } from 'react'

const REQUEST_TIMEOUT_MS = 45000
const PROFILE_BASE_TIMEOUT_MS = 90000
const PROFILE_MAX_TIMEOUT_MS = 240000
const PROFILE_TIMEOUT_PER_VIDEO_MS = 2000
const MAX_DOWNLOAD_COUNT = 100
const DEFAULT_DOWNLOAD_COUNT = 20
const SAMPLE_VIDEO_URL = 'https://www.tiktok.com/@linkfydev/video/7003298855315918085'
const SAMPLE_PROFILE_URL = 'https://www.tiktok.com/@soogii09'

const navigationItems = [
  {
    label: 'Dashboard',
    detail: 'Live fetch workspace',
    action: { kind: 'preset', value: SAMPLE_PROFILE_URL }
  },
  {
    label: 'Single Video',
    detail: 'One direct post link',
    action: { kind: 'preset', value: SAMPLE_VIDEO_URL }
  },
  {
    label: 'Profile Scan',
    detail: 'Resolve recent videos in batches',
    action: { kind: 'preset', value: SAMPLE_PROFILE_URL }
  },
  {
    label: 'Browser Mode',
    detail: 'Open GET /api/download',
    action: { kind: 'browser' }
  },
  {
    label: 'Clear Board',
    detail: 'Remove fetched results',
    action: { kind: 'clear' }
  }
]

const quickActions = [
  {
    title: 'TikTok',
    description: 'Download videos or scan full profiles from TikTok directly.',
    badge: 'TT',
    accent: 'cyan',
    action: { kind: 'preset', value: SAMPLE_VIDEO_URL }
  },
  {
    title: 'YouTube',
    description: 'Download YouTube Shorts or standard videos with ease.',
    badge: 'YT',
    accent: 'red',
    action: { kind: 'preset', value: 'https://youtube.com/shorts/...' }
  },
  {
    title: 'Douyin',
    description: 'Fetch high-quality content from Chinese TikTok (Douyin).',
    badge: 'DY',
    accent: 'slate',
    action: { kind: 'preset', value: 'https://www.douyin.com/...' }
  },
  {
    title: 'Kuaishou & DramaBox',
    description: 'Support for Kuaishou and DramaBox platform links.',
    badge: 'KS',
    accent: 'blue',
    action: { kind: 'preset', value: 'https://www.kuaishou.com/...' }
  }
]

const workflowSteps = [
  {
    step: '01',
    title: 'Paste a link',
    description: 'Use either a single TikTok post URL or a public profile URL.'
  },
  {
    step: '02',
    title: 'Set batch size',
    description: 'Choose how many recent videos each profile fetch should load at one time.'
  },
  {
    step: '03',
    title: 'Choose save location',
    description: 'When you download a video, the app can ask where to save it in supported browsers.'
  }
]

function getResultVideos(result) {
  if (!result) {
    return []
  }

  if (Array.isArray(result.videos) && result.videos.length > 0) {
    return result.videos
  }

  if (result.download_url) {
    return [
      {
        video_id: null,
        title: result.title,
        download_url: result.download_url,
        thumbnail_url: result.thumbnail_url,
        webpage_url: null
      }
    ]
  }

  return []
}

function getVideoKey(video) {
  return video.video_id || video.webpage_url || video.download_url || video.title || ''
}

function clampDownloadCount(value) {
  const numeric = Number.parseInt(value, 10)
  if (Number.isNaN(numeric)) {
    return DEFAULT_DOWNLOAD_COUNT
  }

  return Math.min(MAX_DOWNLOAD_COUNT, Math.max(1, numeric))
}

function formatBytes(bytes) {
  if (!bytes || Number.isNaN(bytes)) return '0.00 MB'
  return (bytes / (1024 * 1024)).toFixed(2) + ' MB'
}

function mergeProfileResults(existing, incoming) {
  if (!existing || existing.mode !== 'profile') {
    return incoming
  }

  const mergedVideos = [...getResultVideos(existing)]
  const seen = new Set(mergedVideos.map(getVideoKey))

  for (const video of getResultVideos(incoming)) {
    const key = getVideoKey(video)
    if (!key || seen.has(key)) {
      continue
    }
    seen.add(key)
    mergedVideos.push(video)
  }

  return {
    ...existing,
    ...incoming,
    video_count: mergedVideos.length,
    scanned_count: (existing.scanned_count ?? 0) + (incoming.scanned_count ?? 0),
    thumbnail_url: existing.thumbnail_url || incoming.thumbnail_url,
    title: existing.title || incoming.title,
    uploader: existing.uploader || incoming.uploader,
    videos: mergedVideos
  }
}

function getRequestTimeoutMs(isProfile, count) {
  if (!isProfile) {
    return REQUEST_TIMEOUT_MS
  }

  return Math.min(
    PROFILE_MAX_TIMEOUT_MS,
    Math.max(PROFILE_BASE_TIMEOUT_MS, count * PROFILE_TIMEOUT_PER_VIDEO_MS)
  )
}

function createFilename(video, index, namingStyle = 'title') {
  let baseName = '';
  if (namingStyle === 'caption' && video.caption) {
    baseName = video.caption;
  } else if (namingStyle === 'sequence') {
    baseName = `video-${index + 1}`;
  } else {
    baseName = video.title || video.video_id || `video-${index + 1}`;
  }

  const sanitizedTitle = baseName
    .replace(/[^\w\s-]/g, '')
    .trim()
    .replace(/\s+/g, '-')
    .toLowerCase()

  if (sanitizedTitle) {
    return `${sanitizedTitle}.mp4`
  }

  if (video.video_id) {
    return `tiktok-video-${video.video_id}.mp4`
  }

  return `tiktok-video-${index + 1}.mp4`
}

function buildDownloadApiUrl(video, index, namingStyle, quality) {
  const params = new URLSearchParams({
    filename: createFilename(video, index, namingStyle),
    quality: quality || 'best'
  })

  if (video.webpage_url) {
    params.set('url', video.webpage_url)
  } else {
    params.set('source', video.download_url)
  }

  return `/api/download-file?${params.toString()}`
}

function downloadWithBrowserFallback(video, index, namingStyle, quality) {
  const link = document.createElement('a')
  link.href = buildDownloadApiUrl(video, index, namingStyle, quality)
  link.download = createFilename(video, index, namingStyle)
  document.body.appendChild(link)
  link.click()
  link.remove()
}

async function writeResponseToWritable(response, writable, onProgress) {
  const contentLength = response.headers.get('content-length')
  const total = contentLength ? parseInt(contentLength, 10) : 0
  let loaded = 0

  if (!response.body) {
    const blob = await response.blob()
    await writable.write(blob)
    await writable.close()
    if (onProgress) onProgress(total || blob.size, total || blob.size)
    return
  }

  const reader = response.body.getReader()

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (value) {
        loaded += value.length
        if (onProgress) onProgress(loaded, total)
      }
      if (done) {
        break
      }
      await writable.write(value)
    }
  } finally {
    await writable.close()
  }
}

async function readErrorMessage(response, fallbackMessage) {
  try {
    const text = await response.text()
    const data = JSON.parse(text)
    return data.detail || data.message || fallbackMessage
  } catch {
    return fallbackMessage
  }
}

function SearchIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="11" cy="11" r="6.5" fill="none" stroke="currentColor" strokeWidth="1.8" />
      <path d="M16 16l4.2 4.2" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  )
}

function LogoIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path
        d="M12 3v8.2l2.8-2.8 1.4 1.4L11.9 14 7.6 9.8 9 8.4l2.8 2.8V3h2.2zM6 18.2h12v2H6z"
        fill="currentColor"
      />
    </svg>
  )
}

function SparkIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 3l1.7 5.3L19 10l-5.3 1.7L12 17l-1.7-5.3L5 10l5.3-1.7L12 3z" fill="currentColor" />
    </svg>
  )
}

function MoonIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>
    </svg>
  )
}

function SunIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="5"></circle>
      <line x1="12" y1="1" x2="12" y2="3"></line>
      <line x1="12" y1="21" x2="12" y2="23"></line>
      <line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line>
      <line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line>
      <line x1="1" y1="12" x2="3" y2="12"></line>
      <line x1="21" y1="12" x2="23" y2="12"></line>
      <line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line>
      <line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>
    </svg>
  )
}

function App() {
  const [url, setUrl] = useState('')
  const [message, setMessage] = useState('')
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [downloadCount, setDownloadCount] = useState(DEFAULT_DOWNLOAD_COUNT)
  const [activeDownloadKey, setActiveDownloadKey] = useState('')
  const [savingAll, setSavingAll] = useState(false)
  const [fetchedUrl, setFetchedUrl] = useState('')
  const [quality, setQuality] = useState('best')
  const [namingStyle, setNamingStyle] = useState('title')
  const [downloadProgress, setDownloadProgress] = useState({})
  const [activePlatform, setActivePlatform] = useState(null)
  const [theme, setTheme] = useState(() => {
    return localStorage.getItem('app-theme') || 'light'
  })

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme)
    localStorage.setItem('app-theme', theme)
  }, [theme])

  const toggleTheme = () => {
    setTheme((prev) => (prev === 'light' ? 'dark' : 'light'))
  }

  const videos = getResultVideos(result)
  const isProfileResult = result?.mode === 'profile'
  const isProfileInput = url.includes('tiktok.com/@') && !url.includes('/video/')
  const supportsSavePicker = typeof window !== 'undefined' && 'showSaveFilePicker' in window
  const supportsDirectoryPicker = typeof window !== 'undefined' && 'showDirectoryPicker' in window
  const normalizedDownloadCount = clampDownloadCount(downloadCount)
  const canLoadMore = Boolean(isProfileResult && result?.has_more && fetchedUrl)
  const hasKnownProfileTotal = result?.mode === 'profile' && result?.total_entries != null
  const resultStats = result
    ? [
        {
          label: 'Mode',
          value: result.mode === 'profile' ? 'Profile batch' : 'Single post'
        },
        {
          label: 'Videos ready',
          value: String(result.video_count ?? videos.length)
        },
        {
          label: 'Posts checked',
          value: String(result.scanned_count ?? videos.length)
        },
        ...(result.mode === 'profile'
          ? [
              {
                label: hasKnownProfileTotal ? 'Total posts' : 'Batch size',
                value: hasKnownProfileTotal
                  ? String(result.total_entries)
                  : String(normalizedDownloadCount)
              },
              {
                label: 'Next batch',
                value: result.has_more ? `From ${(result.next_start_index ?? 0) + 1}` : 'Complete'
              }
            ]
          : [
              {
                label: 'Batch size',
                value: String(normalizedDownloadCount)
              }
            ])
      ]
    : []

  const handleClearResults = () => {
    setResult(null)
    setMessage('')
    setActiveDownloadKey('')
    setSavingAll(false)
    setLoadingMore(false)
    setFetchedUrl('')
  }

  const handleQuickAction = (action) => {
    if (!action) {
      return
    }

    if (action.kind === 'preset') {
      setUrl(action.value)
      setMessage('')
      return
    }

    if (action.kind === 'browser') {
      if (!url.trim()) {
        setMessage('Paste a TikTok URL first to open browser mode.')
        return
      }

      const params = new URLSearchParams({
        url: url.trim(),
        max_results: String(normalizedDownloadCount)
      })
      window.open(`/api/download?${params.toString()}`, '_blank')
      return
    }

    if (action.kind === 'clear') {
      handleClearResults()
    }
  }

  const handleSelectPlatform = (platform) => {
    setActivePlatform(platform)
    if (platform?.action?.value) {
      setUrl(platform.action.value)
    }
    handleClearResults()
  }

  const saveSingleVideo = async (video, index) => {
    const downloadKey = video.video_id || video.download_url || String(index)
    const apiUrl = buildDownloadApiUrl(video, index, namingStyle, quality)

    setActiveDownloadKey(downloadKey)
    setDownloadProgress((prev) => ({ ...prev, [downloadKey]: { loaded: 0, total: 0 } }))

    try {
      if (supportsSavePicker) {
        const fileHandle = await window.showSaveFilePicker({
          suggestedName: createFilename(video, index, namingStyle),
          types: [
            {
              description: 'MP4 video',
              accept: {
                'video/mp4': ['.mp4']
              }
            }
          ]
        })

        const response = await fetch(apiUrl)
        if (!response.ok) {
          const detail = await readErrorMessage(response, 'Unable to download this video right now.')
          throw new Error(detail)
        }

        const writable = await fileHandle.createWritable()
        await writeResponseToWritable(response, writable, (loaded, total) => {
          setDownloadProgress((prev) => ({ ...prev, [downloadKey]: { loaded, total } }))
        })
        setMessage(`Saved ${createFilename(video, index, namingStyle)} successfully.`)
        return
      }

      setMessage('Your browser does not support a save-location picker here, so the app used the standard download flow instead.')
      downloadWithBrowserFallback(video, index, namingStyle, quality)
    } catch (error) {
      if (error?.name === 'AbortError') {
        setMessage('Download was interrupted before it finished.')
      } else if (error?.name !== 'AbortError' && error?.name !== 'NotAllowedError') {
        setMessage(error.message || 'Unable to save this video right now.')
      }
    } finally {
      setActiveDownloadKey('')
      setTimeout(() => {
        setDownloadProgress((prev) => ({ ...prev, [downloadKey]: undefined }))
      }, 2000)
    }
  }

  const handleDownloadAll = async () => {
    if (!videos.length) {
      setMessage('Fetch videos first to unlock bulk downloads.')
      return
    }

    setSavingAll(true)

    try {
      if (supportsDirectoryPicker) {
        const directoryHandle = await window.showDirectoryPicker()
        let savedCount = 0
        const failedFiles = []

        for (const [index, video] of videos.entries()) {
          const fileName = createFilename(video, index, namingStyle)
          const apiUrl = buildDownloadApiUrl(video, index, namingStyle, quality)
          const downloadKey = video.video_id || video.download_url || String(index)

          try {
            const fileHandle = await directoryHandle.getFileHandle(fileName, { create: true })
            const writable = await fileHandle.createWritable()
            const response = await fetch(apiUrl)

            if (!response.ok) {
              const detail = await readErrorMessage(response, `Unable to save ${fileName}.`)
              failedFiles.push(`${fileName}: ${detail}`)
              await writable.abort()
              continue
            }

            await writeResponseToWritable(response, writable, (loaded, total) => {
              setDownloadProgress((prev) => ({ ...prev, [downloadKey]: { loaded, total } }))
            })
            savedCount += 1
          } catch (error) {
            if (error?.name === 'NotAllowedError' || error?.name === 'AbortError') {
              throw error
            }

            failedFiles.push(`${fileName}: ${error.message || 'Unknown save error.'}`)
            continue
          }
        }

        if (failedFiles.length) {
          const preview = failedFiles.slice(0, 2).join(' | ')
          setMessage(`Saved ${savedCount} videos. ${failedFiles.length} failed. ${preview}`)
        } else {
          setMessage(`All ${savedCount} fetched videos were saved to the folder you selected.`)
        }
        return
      }

      videos.forEach((video, index) => {
        window.setTimeout(() => {
          downloadWithBrowserFallback(video, index, namingStyle, quality)
        }, index * 250)
      })
      setMessage('Folder picker is not available here, so the app used the standard multi-download flow.')
    } catch (error) {
      if (error?.name !== 'AbortError' && error?.name !== 'NotAllowedError') {
        setMessage(error.message || 'Unable to save every video right now.')
      }
    } finally {
      setSavingAll(false)
    }
  }

  const fetchResults = async ({ targetUrl, startIndex = 0, append = false }) => {
    const trimmedUrl = targetUrl.trim()
    const targetIsProfile = trimmedUrl.includes('tiktok.com/@') && !trimmedUrl.includes('/video/')
    const timeoutMs = getRequestTimeoutMs(targetIsProfile, normalizedDownloadCount)
    const controller = new AbortController()
    const timeoutId = window.setTimeout(() => {
      controller.abort()
    }, timeoutMs)

    if (append) {
      setLoadingMore(true)
      setMessage('')
    } else {
      setLoading(true)
      setMessage('')
      setResult(null)
      setFetchedUrl('')
    }

    try {
      const response = await fetch('/api/download', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url: trimmedUrl,
          max_results: normalizedDownloadCount,
          start_index: startIndex,
          quality: quality
        }),
        signal: controller.signal
      })

      const text = await response.text()
      let data
      try {
        data = JSON.parse(text)
      } catch {
        data = { message: text || 'Unknown error' }
      }

      if (!response.ok) {
        setMessage(data.detail || data.message || 'Request failed')
      } else {
        if (append) {
          setResult((current) => mergeProfileResults(current, data))
        } else {
          setResult(data)
          setFetchedUrl(trimmedUrl)
        }
      }
    } catch (error) {
      if (error.name === 'AbortError') {
        setMessage(
          targetIsProfile
            ? `This profile batch took longer than ${Math.round(timeoutMs / 1000)} seconds. Try a smaller batch size if you want faster results.`
            : 'Request took too long. Please try again.'
        )
      } else {
        setMessage(error.message)
      }
    } finally {
      window.clearTimeout(timeoutId)
      if (append) {
        setLoadingMore(false)
      } else {
        setLoading(false)
      }
    }
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    await fetchResults({ targetUrl: url, startIndex: 0, append: false })
  }

  const handleLoadMore = async () => {
    if (!canLoadMore || result?.next_start_index == null) {
      setMessage('No additional profile videos are ready to load right now.')
      return
    }

    await fetchResults({
      targetUrl: fetchedUrl,
      startIndex: result.next_start_index,
      append: true
    })
  }

  return (
    <div className="dashboard-shell">
      <div className="ambient ambient-left" />
      <div className="ambient ambient-right" />
      <div className="dashboard-frame">
        <aside className="sidebar">
          <div className="brand">
            <div className="brand-mark">
              <LogoIcon />
            </div>
            <div>
              <strong>VidGrab</strong>
              <span>TikTok capture studio</span>
            </div>
          </div>

          <div className="nav-section-label">Workspace</div>
          <nav className="nav-stack">
            {navigationItems.map((item, index) => (
              <button
                key={item.label}
                type="button"
              className={`nav-item ${item.label === 'Dashboard' && !activePlatform ? 'is-active' : ''}`}
              onClick={() => {
                if (item.label === 'Dashboard') {
                  setActivePlatform(null)
                  handleClearResults()
                } else {
                  handleQuickAction(item.action)
                }
              }}
              >
                <span className="nav-item-title">{item.label}</span>
                <span className="nav-item-detail">{item.detail}</span>
              </button>
            ))}
          </nav>

          <div className="sidebar-card">
            <p className="sidebar-card-label">Current capability</p>
            <h2>Multi-Platform video downloads</h2>
            <p>
              Fetch profile videos in smaller batches, choose save locations in supported browsers, and clear the board without reloading.
            </p>
          </div>
        </aside>

        <section className="workspace">
          <header className="topbar">
            <div className="toolbar-search">
              <SearchIcon />
              <span>Search fetched videos, video ids, or uploader names</span>
            </div>

            <div className="topbar-actions">
              <button
                type="button"
                className="ghost-action"
                onClick={toggleTheme}
                style={{ display: 'flex', alignItems: 'center', gap: '8px', minHeight: '38px', padding: '0 12px' }}
              >
                {theme === 'light' ? <MoonIcon /> : <SunIcon />}
                <span style={{ fontSize: '0.85rem', fontWeight: 'bold' }}>
                  {theme === 'light' ? 'Dark' : 'Light'}
                </span>
              </button>
              <div className="status-pill">Live on localhost</div>
              <div className="avatar-badge">VG</div>
            </div>
          </header>

          <div className="workspace-grid">
            <div className="center-column">
              {!activePlatform ? (
                <section className="panel">
                  <div className="section-bar">
                    <div>
                      <p className="section-tag">Dashboard</p>
                      <h2>Select a platform to start downloading</h2>
                    </div>
                  </div>

                  <div className="action-grid">
                    {quickActions.map((card) => (
                      <button
                        key={card.title}
                        type="button"
                        className={`action-card accent-${card.accent}`}
                        onClick={() => handleSelectPlatform(card)}
                      >
                        <div className="action-badge">{card.badge}</div>
                        <div className="action-copy">
                          <h3>{card.title}</h3>
                          <p>{card.description}</p>
                        </div>
                        <span className="action-cta">Open {card.title}</span>
                      </button>
                    ))}
                  </div>
                </section>
              ) : (
                <>
                  <section className="hero-panel">
                    <div style={{ marginBottom: '20px' }}>
                      <button type="button" className="ghost-action" onClick={() => setActivePlatform(null)}>
                        &larr; Back to Dashboard
                      </button>
                    </div>
                    <div className="panel-kicker">
                      <SparkIcon />
                      {activePlatform.title} Studio
                    </div>

                    <div className="hero-copy">
                      <div>
                        <h1>Paste a {activePlatform.title} link and pull videos in faster batches.</h1>
                        <p>
                          Use one dashboard for single posts, batched profile scans, browser-mode API checks, save-location downloads, and one-click clearing.
                        </p>
                      </div>

                      <div className="hero-highlight-group">
                        <span className="highlight-chip">Load more batches</span>
                        <span className="highlight-chip">Save picker support</span>
                      </div>
                    </div>

                    <form className="hero-form" onSubmit={handleSubmit}>
                  <div className="hero-input-wrap">
                    <div className="hero-input-icon">
                      <SearchIcon />
                    </div>
                    <div className="hero-input-copy">
                      <span className="input-label">{activePlatform.title} URL</span>
                      <input
                        type="url"
                        value={url}
                        onChange={(event) => setUrl(event.target.value)}
                        placeholder={activePlatform.action?.value || "Paste URL here..."}
                        required
                      />
                    </div>
                  </div>

                  <button className="hero-submit" type="submit" disabled={loading}>
                    {loading ? 'Resolving...' : 'Fetch videos'}
                  </button>
                </form>

                <div className="hero-control-strip">
                  <label className="count-control">
                    <span>Batch size</span>
                    <input
                      type="number"
                      min="1"
                      max={String(MAX_DOWNLOAD_COUNT)}
                      value={downloadCount}
                      onChange={(event) => setDownloadCount(clampDownloadCount(event.target.value))}
                    />
                  </label>
                  
                  <label className="count-control">
                    <span>Quality</span>
                    <select value={quality} onChange={(e) => setQuality(e.target.value)} style={{ padding: '0.25rem' }}>
                      <option value="best">Best Quality</option>
                      <option value="1080p">1080p</option>
                      <option value="720p">720p</option>
                      <option value="480p">480p</option>
                    </select>
                  </label>

                  <label className="count-control">
                    <span>File Naming</span>
                    <select value={namingStyle} onChange={(e) => setNamingStyle(e.target.value)} style={{ padding: '0.25rem' }}>
                      <option value="title">Title</option>
                      <option value="caption">Caption</option>
                      <option value="sequence">Sequence (Number)</option>
                    </select>
                  </label>

                  <button type="button" className="ghost-action" onClick={() => setUrl(SAMPLE_VIDEO_URL)}>
                    Use sample post
                  </button>

                  <button type="button" className="ghost-action" onClick={() => setUrl(SAMPLE_PROFILE_URL)}>
                    Use sample profile
                  </button>

                  <button type="button" className="ghost-action danger-action" onClick={handleClearResults}>
                    Clear fetched videos
                  </button>
                </div>

                <div className="hero-footer">
                  {loading && (
                    <div className="loading-inline">
                      <span className="pulse-dot" />
                      <span>
                        {isProfileInput
                          ? `Fetching up to ${normalizedDownloadCount} recent profile videos in this batch.`
                          : 'Resolving a single post link right now.'}
                      </span>
                    </div>
                  )}

                  {loadingMore && (
                    <div className="loading-inline">
                      <span className="pulse-dot" />
                      <span>{`Loading ${normalizedDownloadCount} more profile videos from the next batch.`}</span>
                    </div>
                  )}

                  {!supportsSavePicker && (
                    <div className="loading-inline">
                      <span className="pulse-dot warning-dot" />
                      <span>Save-location picker is limited in this browser, so standard downloads may be used instead.</span>
                    </div>
                  )}
                </div>
              </section>

              {message && (
                <div className={`signal-card ${message.toLowerCase().includes('unable') || message.toLowerCase().includes('failed') || message.toLowerCase().includes('error') ? 'signal-error' : 'signal-info'}`}>
                  <div className="signal-dot" />
                  <div>
                    <strong>Response notice</strong>
                    <p>{message}</p>
                  </div>
                </div>
              )}

              <section className="panel results-panel" id="results-panel">
                <div className="section-bar">
                  <div>
                    <p className="section-tag">Results</p>
                    <h2>Direct download links, thumbnails, and load more controls</h2>
                  </div>
                </div>

                {result ? (
                  <>
                    <div className="results-banner">
                      <div>
                        <p className="results-mode">{isProfileResult ? 'Profile batch ready' : 'Single post ready'}</p>
                        <h3>{result.title || result.uploader || 'Fresh download links are ready'}</h3>
                        <p>{result.message}</p>
                      </div>

                      <div className="results-banner-actions">
                        {isProfileResult && canLoadMore && (
                          <button
                            type="button"
                            className="ghost-action"
                            onClick={handleLoadMore}
                            disabled={loadingMore || loading || savingAll}
                          >
                            {loadingMore ? 'Loading more...' : `Load more (${normalizedDownloadCount})`}
                          </button>
                        )}

                        {isProfileResult && videos.length > 0 && (
                          <button
                            type="button"
                            className="hero-submit compact-button"
                            onClick={handleDownloadAll}
                            disabled={savingAll || loadingMore}
                          >
                            {savingAll ? 'Saving all...' : 'Download loaded videos'}
                          </button>
                        )}

                        <button type="button" className="ghost-action danger-action" onClick={handleClearResults}>
                          Clear fetched videos
                        </button>
                      </div>
                    </div>

                    <div className="stats-grid">
                      {resultStats.map((stat) => (
                        <div key={stat.label} className="stat-card">
                          <span>{stat.label}</span>
                          <strong>{stat.value}</strong>
                        </div>
                      ))}
                    </div>

                    <div className="video-grid">
                      {videos.map((video, index) => {
                        const downloadKey = video.video_id || video.download_url || String(index)
                        const isSavingThisVideo = activeDownloadKey === downloadKey
                        const progressData = downloadProgress[downloadKey]
                        
                        let percent = 0
                        let sizeText = ''
                        if (progressData) {
                          const { loaded, total } = progressData
                          percent = total ? Math.round((loaded / total) * 100) : 0
                          sizeText = total ? `${formatBytes(loaded)} / ${formatBytes(total)}` : formatBytes(loaded)
                        }

                        return (
                          <article
                            className="video-card"
                            key={video.video_id || video.webpage_url || video.download_url || index}
                          >
                            {video.thumbnail_url ? (
                              <img
                                className="thumbnail-preview"
                                src={video.thumbnail_url}
                                alt={video.title || 'TikTok video thumbnail'}
                                loading="lazy"
                              />
                            ) : (
                              <div className="thumbnail-placeholder">
                                <SparkIcon />
                                <span>No thumbnail</span>
                              </div>
                            )}

                            <div className="video-card-body">
                              <p className="video-title">{video.title || `Video ${index + 1}`}</p>

                              <div className="video-meta-stack">
                                {video.video_id && <p className="video-meta">ID {video.video_id}</p>}
                                <p className="video-meta">{createFilename(video, index, namingStyle)}</p>
                              </div>
                              
                              {progressData !== undefined && (
                                <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginTop: '12px', marginBottom: '4px' }}>
                                  <span style={{ fontSize: '0.75rem', color: 'var(--muted)', minWidth: '90px' }}>{sizeText}</span>
                                  <progress className="custom-progress" value={percent} max="100" style={{ marginTop: 0, flex: 1 }}></progress>
                                  <span style={{ fontSize: '0.85rem', color: 'var(--accent-soft)', fontWeight: '700', minWidth: '40px', textAlign: 'right' }}>{percent}%</span>
                                </div>
                              )}

                              <div className="video-actions">
                                <button
                                  type="button"
                                  className="action-link primary-link action-button"
                                  onClick={() => saveSingleVideo(video, index)}
                                  disabled={isSavingThisVideo || savingAll}
                                >
                                  {isSavingThisVideo ? 'Saving...' : 'Download video'}
                                </button>

                                {video.webpage_url && (
                                  <a
                                    className="action-link"
                                    href={video.webpage_url}
                                    target="_blank"
                                    rel="noreferrer"
                                  >
                                    Open post
                                  </a>
                                )}
                              </div>
                            </div>
                          </article>
                        )
                      })}
                    </div>
                  </>
                ) : (
                  <div className="empty-panel">
                    <div className="empty-graphic">
                      <SparkIcon />
                    </div>

                    <div>
                      <p className="section-tag">Ready to fetch</p>
                      <h3>No downloads loaded yet</h3>
                      <p>
                        Start with a TikTok post for one direct link, or a public profile to gather the first batch, then use Load more when you want the next set.
                      </p>
                    </div>
                  </div>
                )}
              </section>
            </>
          )}
            </div>

            <aside className="guide-column">
              <section className="panel guide-panel">
                <div className="section-bar">
                  <div>
                    <p className="section-tag">How it works</p>
                    <h2>Three steps from paste to saved video</h2>
                  </div>
                </div>

                <div className="workflow-list">
                  {workflowSteps.map((item) => (
                    <div key={item.step} className="workflow-step">
                      <div className="workflow-number">{item.step}</div>
                      <div>
                        <h3>{item.title}</h3>
                        <p>{item.description}</p>
                      </div>
                    </div>
                  ))}
                </div>
              </section>

              <section className="panel tip-panel">
                <p className="section-tag">Current target</p>
                <h2>{isProfileInput || isProfileResult ? 'Profile sweep mode' : 'Single post mode'}</h2>
                <p>
                  {isProfileInput || isProfileResult
                    ? `Profile scans currently load up to ${normalizedDownloadCount} recent videos per batch. Use Load more to continue.`
                    : 'Single post mode is the fastest route when you already know the exact TikTok URL you want.'}
                </p>

                <div className="tip-list">
                  <span>Batch loading</span>
                  <span>Save location</span>
                  <span>{supportsDirectoryPicker ? 'Folder picker ready' : 'Browser fallback mode'}</span>
                </div>
              </section>
            </aside>
          </div>
        </section>
      </div>
    </div>
  )
}

export default App

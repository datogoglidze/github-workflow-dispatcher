import { useCallback, useEffect, useRef, useState } from "react"
import type { Workflow } from "@/api/types"
import { listWorkflows } from "@/api/workflows"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { useFetch } from "@/hooks/use-fetch"

const PAGE_SIZE = 15

type WorkflowPage = {
  workflows: Workflow[]
  hasMore: boolean
}

function mergeUniqueWorkflows(lists: Workflow[][]): Workflow[] {
  const seen = new Set<string>()
  const merged: Workflow[] = []
  for (const list of lists) {
    for (const wf of list) {
      if (!seen.has(wf.id)) {
        seen.add(wf.id)
        merged.push(wf)
      }
    }
  }
  return merged
}

export function WorkflowSelect({
  value,
  onChange,
  disabled,
}: {
  value: Workflow | null
  onChange: (workflow: Workflow) => void
  disabled?: boolean
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")
  const [debounced, setDebounced] = useState("")
  const [page, setPage] = useState(0)
  const [accumulated, setAccumulated] = useState<Workflow[]>([])

  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(query.trim()), 300)
    return () => window.clearTimeout(timer)
  }, [query])

  // Reset when query or open state changes
  useEffect(() => {
    setAccumulated([])
    setPage(0)
  }, [debounced, open])

  const { data, error, loading } = useFetch<WorkflowPage | null>(
    async () => {
      if (!open) return null
      const baseParams = {
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
        "is_dispatchable[eq]": true,
        "state[eq]": "active",
      }
      if (!debounced) {
        const res = await listWorkflows(baseParams)
        return {
          workflows: res.workflows,
          hasMore: (page + 1) * PAGE_SIZE < res.total,
        }
      }
      const pattern = `%${debounced}%`
      const [byName, byRepo] = await Promise.all([
        listWorkflows({ ...baseParams, "name[ilike]": pattern }),
        listWorkflows({ ...baseParams, "repository.full_name[ilike]": pattern }),
      ])
      return {
        workflows: mergeUniqueWorkflows([byName.workflows, byRepo.workflows]),
        hasMore: (page + 1) * PAGE_SIZE < Math.max(byName.total, byRepo.total),
      }
    },
    [open, debounced, page],
  )

  useEffect(() => {
    if (data?.workflows) {
      setAccumulated((prev) =>
        page === 0 ? data.workflows : mergeUniqueWorkflows([prev, data.workflows]),
      )
    }
  }, [data, page])

  const observerRef = useRef<IntersectionObserver | null>(null)
  useEffect(() => {
    return () => {
      observerRef.current?.disconnect()
    }
  }, [])

  const lastItemRef = useCallback(
    (node: HTMLButtonElement | null) => {
      if (observerRef.current) {
        observerRef.current.disconnect()
        observerRef.current = null
      }
      if (loading || !node || !data?.hasMore) return

      observerRef.current = new IntersectionObserver((entries) => {
        if (entries[0]?.isIntersecting) {
          setPage((p) => p + 1)
        }
      })
      observerRef.current.observe(node)
    },
    [loading, data?.hasMore],
  )

  return (
    <Popover modal={true} open={disabled ? false : open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="outline"
          className="w-full justify-start font-normal"
          disabled={disabled}
          aria-expanded={open}
        >
          {value ? (
            <span className="truncate">
              {value.repository?.full_name ?? "Unknown repository"}
              <span className="text-muted-foreground"> / {value.name}</span>
            </span>
          ) : (
            <span className="text-muted-foreground">Select a workflow</span>
          )}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-96 p-2">
        <Input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search workflow or repository"
          className="mb-2 h-8 text-xs"
          aria-label="Search workflows or repositories"
          autoFocus
        />
        {error ? <p className="mb-2 px-1 text-xs text-destructive">{error.message}</p> : null}

        <div
          className="max-h-64 space-y-1 overflow-y-auto overscroll-contain px-1"
          onWheel={(event) => event.stopPropagation()}
        >
          {accumulated.length === 0 && !loading && !error ? (
            <p className="py-2 text-center text-xs text-muted-foreground">No workflows found</p>
          ) : (
            accumulated.map((workflow, index) => {
              const isLast = index === accumulated.length - 1
              return (
                <button
                  key={workflow.id}
                  ref={isLast ? lastItemRef : null}
                  type="button"
                  className="flex w-full flex-col rounded-md px-2 py-1.5 text-left hover:bg-muted"
                  onClick={() => {
                    onChange(workflow)
                    setOpen(false)
                  }}
                >
                  <span className="text-xs text-muted-foreground">
                    {workflow.repository?.full_name ?? "Unknown repository"}
                  </span>
                  <span className="text-sm">{workflow.name}</span>
                  <span className="font-mono text-xs text-muted-foreground">{workflow.path}</span>
                </button>
              )
            })
          )}
          {loading && (
            <div className="py-2 text-center">
              <span className="text-xs text-muted-foreground">Loading…</span>
            </div>
          )}
        </div>
      </PopoverContent>
    </Popover>
  )
}

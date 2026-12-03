import { useMemo } from 'react'
import ServiceCard from './ServiceCard'
import { adaptServiceCard } from '../../utils/systemHealthAdapters'

/**
 * ServiceGrid
 *
 * Props
 * -----
 * services : ServiceHealthResponse[]  - from useSystemHealth()
 *
 * One card per service the backend reports.  There is no built-in fallback:
 * if the backend returns nothing, the grid says so.
 */
const ServiceGrid = ({ services = [] }) => {
  const cards = useMemo(() => services.map(adaptServiceCard), [services])

  if (cards.length === 0) {
    return (
      <div className="glass-card rounded-xl p-6 text-sm text-on-surface-variant font-mono">
        No service data available.
      </div>
    )
  }

  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-gutter">
      {cards.map((card) => (
        <ServiceCard key={card.title} {...card} />
      ))}
    </div>
  )
}

export default ServiceGrid

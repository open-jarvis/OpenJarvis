import { EnergyDashboard } from '../components/Dashboard/EnergyDashboard';
import { CostComparison } from '../components/Dashboard/CostComparison';
import { TraceDebugger } from '../components/Dashboard/TraceDebugger';
import { Overview } from '../components/Dashboard/Overview';

export function DashboardPage() {
  return (
    <div className="flex-1 overflow-y-auto">
      <Overview />
      <div className="max-w-[1180px] mx-auto px-6 pb-10">
        <div className="oj-label mb-3">05 / Energy, cost and traces</div>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-4">
          <EnergyDashboard />
          <CostComparison />
        </div>
        <TraceDebugger />
      </div>
    </div>
  );
}

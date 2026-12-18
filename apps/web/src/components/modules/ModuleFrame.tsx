import React from 'react';
import { ArrowLeft } from 'lucide-react';
import { ModuleItem } from './ModuleCard';

interface ModuleFrameProps {
  mod: ModuleItem;
  onBack: () => void;
}

export const ModuleFrame: React.FC<ModuleFrameProps> = ({ mod, onBack }) => {
  const entryPath = (mod.ui?.entry || '/dashboard/').replace(/^\/+/, '');
  const src = `/modules/${mod.id}/ui/${entryPath}`;

  return (
    <div className="flex flex-col h-full w-full">
      <div className="px-4 py-2 bg-[#0b1120] border-b border-[#1a263e] flex items-center justify-between text-xs">
        <button
          onClick={onBack}
          className="px-2.5 py-1 rounded bg-[#101827] border border-[#1e2b45] text-slate-200 flex items-center gap-1.5"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          Back to Modules
        </button>
        <span className="font-semibold text-slate-200">
          {mod.name} (Embedded via Baymax Authenticated Proxy)
        </span>
      </div>
      <iframe
        title={`${mod.name} Dashboard`}
        src={src}
        sandbox="allow-scripts allow-forms allow-same-origin"
        className="flex-1 w-full border-0 bg-[#090d16]"
      />
    </div>
  );
};

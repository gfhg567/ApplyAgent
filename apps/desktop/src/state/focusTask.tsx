import { createContext, useContext } from 'react';

export interface FocusTaskValue {
  focusTaskId: string | null;
  setFocusTaskId: (taskId: string | null) => void;
}

export const FocusTaskContext = createContext<FocusTaskValue>({
  focusTaskId: null,
  setFocusTaskId: () => undefined,
});

export function useFocusTask(): FocusTaskValue {
  return useContext(FocusTaskContext);
}

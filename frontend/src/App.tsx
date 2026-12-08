import { useEffect } from 'react';
import { BrowserRouter } from 'react-router-dom';
import { useDispatch, useSelector } from 'react-redux';
import { AppRoutes } from './routes/AppRoutes';
import { AppDispatch, RootState } from './store';
import { restoreSession } from './store/authSlice';

export default function App() {
  const dispatch = useDispatch<AppDispatch>();
  const isInitialized = useSelector((state: RootState) => state.auth.isInitialized);

  useEffect(() => {
    if (!isInitialized) {
      dispatch(restoreSession());
    }
  }, [dispatch, isInitialized]);

  return (
    <BrowserRouter>
      <AppRoutes />
    </BrowserRouter>
  );
}

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './i18n';
import './lib/helpRegistry'; // [help] placeholder values of the (i) help texts
import './index.css';
import { App } from './App';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

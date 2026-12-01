export function analysisConfigurationError(settings, soundAnalysisEnabled=false) {
  if (!String(settings.ollama_model || '').trim()) return '실행 환경에서 내용 분석 모델을 선택하세요.';
  if (!settings.stt_enabled && !String(settings.vision_model || '').trim() && !soundAnalysisEnabled) {
    return '음성 인식, 화면 분석 모델 또는 방송 소리 모델 분석을 선택하세요.';
  }
  return '';
}

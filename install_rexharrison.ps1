# Meeting Processor — Install on rexharrison (Windows + GPU)
# Run in PowerShell: .\install_rexharrison.ps1

Write-Host "=== Meeting Processor Setup (rexharrison) ===" -ForegroundColor Cyan
Write-Host ""

# Step 1: Check Python
Write-Host "Checking Python..." -ForegroundColor Yellow
$pyVersion = python --version 2>&1
Write-Host "  $pyVersion" -ForegroundColor Green

# Step 2: Check CUDA
Write-Host "Checking CUDA..." -ForegroundColor Yellow
$nvidiaSmi = nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>&1
Write-Host "  GPU: $nvidiaSmi" -ForegroundColor Green

# Step 3: Check PyTorch CUDA
Write-Host "Checking PyTorch CUDA support..." -ForegroundColor Yellow
$torchCuda = python -c "import torch; print(f'torch {torch.__version__}, CUDA: {torch.cuda.is_available()}, Device: {torch.cuda.get_device_name(0) if torch.cuda.is_available() else \"none\"}')" 2>&1
if ($LASTEXITCODE -eq 0) {
    Write-Host "  $torchCuda" -ForegroundColor Green
} else {
    Write-Host "  PyTorch not installed or no CUDA support" -ForegroundColor Red
    Write-Host "  Installing PyTorch with CUDA..." -ForegroundColor Yellow
    pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
}

# Step 4: Install WhisperX
Write-Host ""
Write-Host "Installing WhisperX..." -ForegroundColor Yellow
$hasWhisperx = python -c "import whisperx; print('ok')" 2>&1
if ($hasWhisperx -eq "ok") {
    Write-Host "  WhisperX already installed" -ForegroundColor Green
} else {
    pip install git+https://github.com/m-bain/whisperX.git
}

# Step 5: Install pyannote
Write-Host ""
Write-Host "Installing pyannote.audio..." -ForegroundColor Yellow
$hasPyannote = python -c "from pyannote.audio import Pipeline; print('ok')" 2>&1
if ($hasPyannote -eq "ok") {
    Write-Host "  pyannote.audio already installed" -ForegroundColor Green
} else {
    pip install pyannote.audio
}

# Step 6: Install FastAPI + uvicorn
Write-Host ""
Write-Host "Installing FastAPI + uvicorn..." -ForegroundColor Yellow
pip install fastapi uvicorn python-multipart --quiet

# Step 7: Check HuggingFace token
Write-Host ""
Write-Host "Checking HuggingFace token..." -ForegroundColor Yellow
if ($env:HF_TOKEN) {
    Write-Host "  HF_TOKEN is set" -ForegroundColor Green
} else {
    Write-Host "  HF_TOKEN is NOT set" -ForegroundColor Red
    Write-Host "  Pyannote speaker diarization requires a HuggingFace token." -ForegroundColor Red
    Write-Host "  1. Go to https://huggingface.co/settings/tokens" -ForegroundColor White
    Write-Host "  2. Create a token with 'read' permission" -ForegroundColor White
    Write-Host "  3. Accept the pyannote model terms at:" -ForegroundColor White
    Write-Host "     https://huggingface.co/pyannote/speaker-diarization-3.1" -ForegroundColor White
    Write-Host "     https://huggingface.co/pyannote/segmentation-3.0" -ForegroundColor White
    Write-Host "  4. Set the token:" -ForegroundColor White
    Write-Host '     $env:HF_TOKEN = "hf_your_token_here"' -ForegroundColor Cyan
    Write-Host '     [System.Environment]::SetEnvironmentVariable("HF_TOKEN", "hf_your_token_here", "User")' -ForegroundColor Cyan
}

# Step 8: Summary
Write-Host ""
Write-Host "=== Setup Complete ===" -ForegroundColor Cyan
Write-Host ""
Write-Host "To run:" -ForegroundColor Yellow
Write-Host '  $env:HF_TOKEN = "hf_..."  # if not set permanently' -ForegroundColor White
Write-Host "  python service.py" -ForegroundColor White
Write-Host ""
Write-Host "Service will start at http://0.0.0.0:8765" -ForegroundColor White
Write-Host "Health check: http://192.168.0.195:8765/healthz" -ForegroundColor White
Write-Host ""

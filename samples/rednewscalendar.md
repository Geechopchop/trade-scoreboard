// Sample red-news calendar (Pine-shaped) for Trade Scoreboard self-test.
// Synthetic dates for demo only.

export isNFPCPIDay() =>
    (y==2025 and m==1 and (d==5 or d==12)) or
    (y==2025 and m==2 and (d==5 or d==12)) or
    (y==2025 and m==3 and (d==5 or d==12)) or
    (y==2025 and m==4 and (d==5 or d==12)) or
    (y==2025 and m==5 and (d==5 or d==12)) or
    (y==2025 and m==6 and (d==5 or d==12)) or
    (y==2025 and m==7 and (d==5 or d==12)) or
    (y==2025 and m==8 and (d==5 or d==12)) or
    (y==2025 and m==9 and (d==5 or d==12)) or
    (y==2025 and m==10 and (d==5 or d==12)) or
    (y==2025 and m==11 and (d==5 or d==12)) or
    (y==2025 and m==12 and (d==5 or d==12)) or
    (y==2026 and m==1 and (d==9 or d==15)) or
    (y==2026 and m==2 and (d==5 or d==12)) or
    (y==2026 and m==3 and (d==5 or d==12)) or
    (y==2026 and m==4 and (d==5 or d==12)) or
    (y==2026 and m==5 and (d==5 or d==12)) or
    (y==2026 and m==6 and (d==5 or d==12)) or
    (y==2026 and m==7 and (d==5 or d==12)) or
    (y==2026 and m==8 and (d==5 or d==12)) or
    (y==2026 and m==9 and (d==4 or d==11)) or
    (y==2026 and m==10 and (d==5 or d==12)) or
    (y==2026 and m==11 and (d==5 or d==12)) or
    (y==2026 and m==12 and (d==5 or d==12)) or
    false

export isFOMCFedDay() =>
    (y==2026 and m==1 and (d==28)) or
    (y==2026 and m==3 and (d==18)) or
    (y==2026 and m==4 and (d==29)) or
    (y==2026 and m==6 and (d==17)) or
    (y==2026 and m==7 and (d==29)) or
    (y==2026 and m==9 and (d==16)) or
    (y==2026 and m==10 and (d==28)) or
    (y==2026 and m==12 and (d==9)) or
    (y==2025 and m==1 and (d==3)) or
    (y==2025 and m==1 and (d==10)) or
    (y==2025 and m==1 and (d==17)) or
    (y==2025 and m==1 and (d==24)) or
    (y==2025 and m==2 and (d==3)) or
    (y==2025 and m==2 and (d==10)) or
    (y==2025 and m==2 and (d==17)) or
    (y==2025 and m==2 and (d==24)) or
    (y==2025 and m==3 and (d==3)) or
    (y==2025 and m==3 and (d==10)) or
    (y==2025 and m==3 and (d==17)) or
    (y==2025 and m==3 and (d==24)) or
    (y==2025 and m==4 and (d==3)) or
    (y==2025 and m==4 and (d==10)) or
    (y==2025 and m==4 and (d==17)) or
    (y==2025 and m==4 and (d==24)) or
    (y==2025 and m==5 and (d==3)) or
    (y==2025 and m==5 and (d==10)) or
    (y==2025 and m==5 and (d==17)) or
    (y==2025 and m==5 and (d==24)) or
    (y==2025 and m==6 and (d==3)) or
    (y==2025 and m==6 and (d==10)) or
    (y==2025 and m==6 and (d==17)) or
    (y==2025 and m==6 and (d==24)) or
    (y==2025 and m==7 and (d==3)) or
    (y==2025 and m==7 and (d==10)) or
    (y==2025 and m==7 and (d==17)) or
    (y==2025 and m==7 and (d==24)) or
    (y==2025 and m==8 and (d==3)) or
    (y==2025 and m==8 and (d==10)) or
    (y==2025 and m==8 and (d==17)) or
    (y==2025 and m==8 and (d==24)) or
    (y==2025 and m==9 and (d==3)) or
    (y==2025 and m==9 and (d==10)) or
    (y==2025 and m==9 and (d==17)) or
    (y==2025 and m==9 and (d==24)) or
    (y==2025 and m==10 and (d==3)) or
    (y==2025 and m==10 and (d==10)) or
    (y==2025 and m==10 and (d==17)) or
    (y==2025 and m==10 and (d==24)) or
    (y==2025 and m==11 and (d==3)) or
    (y==2025 and m==11 and (d==10)) or
    (y==2025 and m==11 and (d==17)) or
    (y==2025 and m==11 and (d==24)) or
    (y==2025 and m==12 and (d==3)) or
    (y==2025 and m==12 and (d==10)) or
    (y==2025 and m==12 and (d==17)) or
    (y==2025 and m==12 and (d==24)) or
    (y==2026 and m==1 and (d==3)) or
    (y==2026 and m==1 and (d==10)) or
    (y==2026 and m==1 and (d==17)) or
    (y==2026 and m==1 and (d==24)) or
    (y==2026 and m==2 and (d==3)) or
    (y==2026 and m==2 and (d==10)) or
    (y==2026 and m==2 and (d==17)) or
    (y==2026 and m==2 and (d==24)) or
    (y==2026 and m==3 and (d==3)) or
    (y==2026 and m==3 and (d==10)) or
    (y==2026 and m==3 and (d==17)) or
    (y==2026 and m==3 and (d==24)) or
    (y==2026 and m==4 and (d==3)) or
    (y==2026 and m==4 and (d==10)) or
    (y==2026 and m==4 and (d==17)) or
    (y==2026 and m==4 and (d==24)) or
    (y==2026 and m==5 and (d==3)) or
    (y==2026 and m==5 and (d==10)) or
    (y==2026 and m==5 and (d==17)) or
    (y==2026 and m==5 and (d==24)) or
    (y==2026 and m==6 and (d==3)) or
    (y==2026 and m==6 and (d==10)) or
    (y==2026 and m==6 and (d==17)) or
    (y==2026 and m==6 and (d==24)) or
    (y==2026 and m==7 and (d==3)) or
    (y==2026 and m==7 and (d==10)) or
    (y==2026 and m==7 and (d==17)) or
    (y==2026 and m==7 and (d==24)) or
    (y==2026 and m==8 and (d==3)) or
    (y==2026 and m==8 and (d==10)) or
    (y==2026 and m==8 and (d==17)) or
    (y==2026 and m==8 and (d==24)) or
    (y==2026 and m==9 and (d==3)) or
    (y==2026 and m==9 and (d==10)) or
    (y==2026 and m==9 and (d==17)) or
    (y==2026 and m==9 and (d==24)) or
    (y==2026 and m==10 and (d==3)) or
    (y==2026 and m==10 and (d==10)) or
    (y==2026 and m==10 and (d==17)) or
    (y==2026 and m==10 and (d==24)) or
    (y==2026 and m==11 and (d==3)) or
    (y==2026 and m==11 and (d==10)) or
    (y==2026 and m==11 and (d==17)) or
    (y==2026 and m==11 and (d==24)) or
    (y==2026 and m==12 and (d==3)) or
    (y==2026 and m==12 and (d==10)) or
    (y==2026 and m==12 and (d==17)) or
    (y==2026 and m==12 and (d==24)) or
    false

export isMarketClosed() =>
    (y==2025 and m==1 and (d==1)) or
    (y==2025 and m==2 and (d==17)) or
    (y==2025 and m==5 and (d==26)) or
    (y==2025 and m==6 and (d==19)) or
    (y==2025 and m==7 and (d==4)) or
    (y==2025 and m==9 and (d==1)) or
    (y==2025 and m==9 and (d==7)) or
    (y==2025 and m==11 and (d==27)) or
    (y==2025 and m==12 and (d==25)) or
    (y==2026 and m==1 and (d==1)) or
    (y==2026 and m==2 and (d==17)) or
    (y==2026 and m==5 and (d==26)) or
    (y==2026 and m==6 and (d==19)) or
    (y==2026 and m==7 and (d==4)) or
    (y==2026 and m==9 and (d==1)) or
    (y==2026 and m==9 and (d==7)) or
    (y==2026 and m==11 and (d==27)) or
    (y==2026 and m==12 and (d==25)) or
    false

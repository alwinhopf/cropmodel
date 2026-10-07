import pandas as pd
from cropmodel_data.writers import write_wth


def test_four_digit_weather_date_header_matches_native_reader(tmp_path):
    dates=pd.date_range('1981-01-01','2020-12-31')
    frame=pd.DataFrame(dict(date=dates,radiation_mj_m2=12.,tmax_c=18.,tmin_c=1.,rain_mm=0.))
    frame.loc[frame.index[-1],'rain_mm']=817.4
    path=tmp_path/'TEST.WTH'
    write_wth(frame,path,30.,-87.,tav=20.,amp=15.)
    lines=path.read_text().splitlines()
    assert lines[0].startswith('$WEATHER')
    date_end=lines[3].index('DATE')+4
    assert date_end==7
    assert lines[4][:date_end]=='1981001'
    assert lines[-1][:date_end]=='2020366'
    assert float(lines[-1][25:31])==817.4

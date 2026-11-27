'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const moneyFormat=new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',maximumFractionDigits:0});
  const numberFormat=new Intl.NumberFormat('en-US',{maximumFractionDigits:2});
  const money = n => n==null?'—':moneyFormat.format(Math.abs(n)<.5?0:n);
  const number = n => n==null?'—':numberFormat.format(n);
  const percent = n => n==null?'—':number(n*100)+'%';
  const pct = n => n==null?'—':number(n)+'%';
  const difference = (a,b) => a==null||b==null?null:a-b;
  const n = id => Number($(id).value);
  const clone = obj => JSON.parse(JSON.stringify(obj));
  const labels = {index:'Index',long_only_di:'Long-only harvesting',core_130_30:'Core 130/30',harvest:'Harvest + rebalance',no_harvest:'Rebalance, no harvest',benchmark:'Index benchmark'};
  const descriptions = {
    exits:['Exit strategy comparison','Set a common horizon and return assumption for each exit policy.','Annual return and loss assumptions. Historical tax-lot exits and estate/gift taxes are not included.'],
    one_time:['One-time capital gains','Choose the year and tax character of a single outside gain.','One event at $0, $1M, $3M or $5M. Break-even uses the annual scenario model, not a historical backtest.'],
    historical:['Rebalancing and loss harvesting','Set the portfolio, replacement securities and trading rules.','Scheduled 130/30 targets with replacement positions. Full wash-sale matching and borrow constraints remain outside this model.'],
    cohort:['Portfolio sampling results','Set the universe, portfolio size and number of draws.','Random portfolios use the supplied universe. The included example is synthetic; verified historical index membership is not supplied.']
  };
  let mode='historical', scenarioMode='exits', base, lastResult, busy=false, strategyView='core_130_30', activeJob=null;
  const positionDrafts={}; let positionKey=null;
  const observed=()=>$('model-basis').value==='observed';
  function section(id,visible) {
    $(id).hidden=!visible;
    $(id).querySelectorAll('input,select,textarea').forEach(el => {el.disabled=!visible;});
  }
  function markDirty() {
    if (!lastResult) return;
    $('download').disabled=true;
    if($('strategy-view'))$('strategy-view').disabled=true;
    $('output').classList.add('dirty');
    $('status').textContent='Parameters changed. Run again to update results.';
  }
  function sourceFields() {
    const historical=observed()||['historical','cohort'].includes(mode);
    const source=$('data-source').value, synthetic=source==='synthetic';
    section('history-upload-label',historical&&source==='uploaded');
    section('review-label',historical&&!synthetic);
    $('data-note').textContent={
      synthetic:'Synthetic observations for testing.',
      local_cache:'Saved Yahoo daily prices, splits and dividends. The snapshot is retained for exact replay.',
      uploaded:'Upload a price snapshot or a request.json from a study export.',
      live:'Fetch observed prices. The study requires complete security and session coverage.'
    }[source];
  }
  function applyPreset() {
    if(!base)return;
    const c=observed()?base.observed:base.historical;
    const fields={cash:'initial_cash',start:'start_date',end:'end_date',benchmark:'benchmark',rebalance:'rebalance_every_sessions',threshold:'harvest_threshold_pct',manager:'manager_pct',advisor:'advisor_pct',finance:'financing_pct',borrow:'borrow_pct',rebate:'rebate_pct',trade:'transaction_pct','tax-st':'tax_st_pct','tax-lt':'tax_lt_pct',maintenance:'maintenance_equity_to_gross_pct'};
    for(const [id,key] of Object.entries(fields))if(c[key]!==undefined)$(id).value=c[key];
    $('outside-year').value=observed()?2021:2020;$('samples').value=observed()?100:20;
    $('samples-preset').value='1000';$('workers').value='1';
    $('data-source').value=observed()?(base.observed_cache_available?'local_cache':'live'):'synthetic';
    $('replacement-reviewed').checked=observed();
    positionKey=null;
  }
  function savePositions() {
    if(positionKey)positionDrafts[positionKey]=$('positions').value;
  }
  function syncStudyNavigation() {
    const scenario=['exits','one_time'].includes(mode);
    const group=scenario?'scenarios':mode==='cohort'?'sampling':'strategy';
    if(scenario)scenarioMode=mode;
    document.querySelectorAll('[data-study-group], [data-mode]').forEach(button=>{
      const active=button.dataset.studyGroup?button.dataset.studyGroup===group:button.dataset.mode===mode;
      if(active)button.setAttribute('aria-current','page');
      else button.removeAttribute('aria-current');
    });
    document.querySelector('[data-study-group="scenarios"]').setAttribute('aria-expanded',String(scenario));
    $('scenario-engines').hidden=!scenario;
  }
  function setMode(next) {
    savePositions();
    mode=next;lastResult=null;$('download').disabled=true;
    syncStudyNavigation();
    const annual=!observed()&&['exits','one_time'].includes(mode);
    section('annual-fields',annual);section('historical-fields',!annual);
    section('exit-fields',annual&&mode==='exits');section('gain-fields',annual&&mode==='one_time');
    section('cohort-fields',mode==='cohort');section('membership-input',mode==='cohort'&&!observed());
    section('samples-number-label',mode==='cohort'&&!observed());
    section('samples-preset-label',mode==='cohort'&&observed());
    section('workers-label',mode==='cohort'&&observed());
    section('compare-exposures-label',mode==='historical'&&observed());
    section('client-limits',mode==='historical'&&observed());
    section('historical-gain-label',!annual&&!(mode==='one_time'&&observed()));
    $('fixed-universe-note').hidden=mode!=='cohort'||!observed();
    section('observed-exit-fields',observed()&&mode==='exits');section('observed-gain-fields',observed()&&mode==='one_time');
    section('maintenance-label',observed());sourceFields();
    $('positions-label').textContent=mode==='cohort'?'Stock pool and replacements':'Positions and replacements';
    $('positions-note').textContent=observed()&&mode==='cohort'?'One row per universe stock: ticker, side placeholder, weight placeholder, replacement. Random draws assign the long/short books; the displayed map stays fixed.':'One row per position: ticker, long/short, relative weight, replacement ticker.';
    $('data-source').querySelector('option[value=synthetic]').disabled=observed();
    $('data-source').querySelector('option[value=local_cache]').disabled=!observed();
    const key=$('model-basis').value+'-'+(mode==='cohort'?'pool':'positions');
    if(base&&!annual){
      const c=observed()?base.observed:base.historical;
      const rows=mode==='cohort'?Object.entries(c.substitutes).map(([t,v],i)=>`${t},${i%2?'short':'long'},1,${v.ticker}`).join('\n'):c.positions.map(p=>`${p.ticker},${p.side},${p.weight},${c.substitutes[p.ticker].ticker}`).join('\n');
      $('positions').value=positionDrafts[key]??rows;
    }
    positionKey=!annual?key:null;
    $('result-title').textContent=descriptions[mode][0];
    $('study-description').textContent=observed()?'Use the same observed prices and tax-lot rules across comparisons.':descriptions[mode][1];
    $('result-label').textContent=observed()?'Historical tax lots':annual?'Annual scenario':'Earlier historical model';
    $('result-label').classList.remove('synthetic');
    $('basis-note').textContent=observed()?'Observed prices; hypothetical holdings and costs. The same lot engine supports all four analyses.':'Earlier models remain available to reproduce previous exports. Their rules and defaults differ from the historical lot engine.';
    $('scope-note').textContent=observed()?({historical:'Rebalancing, temporary securities, wash deferrals and matched controls. Final wealth includes all modeled taxes.',exits:'Compare full sale, 3–5-year withdrawals, extension reduction, death and gifts using the same historical tax lots.',one_time:'One calendar-year outside gain. Compare Index, a long-only harvesting basket and Core 130/30 after costs and final taxes.',cohort:'Random portfolios from a fixed documented stock pool. This is not a point-in-time S&P 500 backtest.'}[mode]):descriptions[mode][2];
    $('error').hidden=true;$('output').classList.remove('dirty');
    $('output').innerHTML='<div class="empty panel"><h3>Ready for a comparison</h3><p>Review the dates, holdings and assumptions, then select Run analysis.</p></div>';
    $('status').textContent='Ready to calculate.';
  }
  function reset() {
    HTMLFormElement.prototype.reset.call($('study-form'));strategyView='core_130_30';
    for(const key of Object.keys(positionDrafts))delete positionDrafts[key];
    applyPreset();setMode(mode);
  }
  async function fileJson(id) {
    const file=$(id).files[0];
    if(!file)throw Error('Select the price observations JSON file.');
    if(file.size>4500000)throw Error('Use a price file smaller than 4.5 MB for this browser study.');
    const data=JSON.parse(await file.text());
    return data?.history??data;
  }
  function parseMembership(text) {
    // Standard CSV with quoted cells and escaped quotes; no silent row skipping.
    const rows=[];let row=[],cell='',quoted=false;
    for(let i=0;i<text.length;i++) {
      const c=text[i];
      if(c==='"'){if(quoted&&text[i+1]==='"'){cell+='"';i++;}else quoted=!quoted;}
      else if(c===','&&!quoted){row.push(cell);cell='';}
      else if((c==='\n'||c==='\r')&&!quoted){if(c==='\r'&&text[i+1]==='\n')i++;row.push(cell);if(row.some(s=>s.trim()))rows.push(row);row=[];cell='';}
      else cell+=c;
    }
    if(quoted)throw Error('Membership CSV contains an unclosed quote.');
    row.push(cell);if(row.some(s=>s.trim()))rows.push(row);
    const keys=(rows.shift()||[]).map(s=>s.replace(/^\uFEFF/,'').trim());
    return rows.map(values=>{
      if(values.length!==keys.length)throw Error('Membership CSV has inconsistent columns.');
      const r=Object.fromEntries(keys.map((k,i)=>[k,values[i].trim()]));
      r.point_in_time_verified=String(r.point_in_time_verified||'').toLowerCase()==='true';return r;
    });
  }
  async function request() {
    if(!observed()&&['exits','one_time'].includes(mode)) {
      const c=clone(base.annual);
      c.initial_cash=n('cash');c.horizon_years=n('horizon');c.market_price_returns=Array(10).fill(n('return')/100);
      c.tax_st=n('tax-st')/100;c.tax_lt=n('tax-lt')/100;c.ordinary_tax_rate=c.tax_st;
      c.outside_st_gains=Array(10).fill(n('annual-gain'));c.outside_lt_gains=Array(10).fill(0);
      for(const s of c.strategies) {
        s.advisor_fee=n('advisor')/100;
        if(s.name==='core_130_30')Object.assign(s,{manager_fee:n('manager')/100,long_financing_rate:n('finance')/100,short_borrow_rate:n('borrow')/100,short_rebate_rate:n('rebate')/100});
      }
      return {mode,config:c,event_year:n('event-year'),character:$('gain-character').value,
        stepup_long_fraction:n('stepup')/100,gift_year:n('gift-year'),recipient_tax_st:n('recipient-st')/100,recipient_tax_lt:n('recipient-lt')/100};
    }
    const c=clone(observed()?base.observed:base.historical),source=$('data-source').value;
    if(source!=='synthetic'&&!$('replacement-reviewed').checked)throw Error('Review the replacement-security assumptions and check the box before running.');
    c.initial_cash=n('cash');c.start_date=$('start').value;c.end_date=$('end').value;c.benchmark=$('benchmark').value.trim().toUpperCase();
    c.positions=[];c.substitutes={};
    for(const line of $('positions').value.trim().split(/\r?\n/)) {
      const parts=line.split(',').map(x=>x.trim());
      if(parts.length!==4||!['long','short'].includes(parts[1])||!Number.isFinite(Number(parts[2]))||Number(parts[2])<=0)throw Error('Each position must be: ticker, long/short, positive weight, replacement ticker.');
      const ticker=parts[0].toUpperCase();
      c.positions.push({ticker,side:parts[1],weight:Number(parts[2])});
      c.substitutes[ticker]={ticker:parts[3].toUpperCase(),reviewed_not_substantially_identical:true};
    }
    Object.assign(c,{rebalance_every_sessions:n('rebalance'),harvest_threshold_pct:n('threshold'),
      financing_pct:n('finance'),borrow_pct:n('borrow'),rebate_pct:n('rebate'),manager_pct:n('manager'),advisor_pct:n('advisor'),
      transaction_pct:n('trade'),tax_st_pct:n('tax-st'),tax_lt_pct:n('tax-lt'),ordinary_tax_pct:n('tax-st'),dividend_tax_pct:n('tax-lt'),
      outside_gain_events:mode==='one_time'||!n('historical-gain')?[]:
        [{year:n('outside-year'),amount:n('historical-gain'),character:'st'}]});
    const r={mode,config:c,data_source:source,samples:n('samples'),seed:n('seed'),long_count:n('n-long'),short_count:n('n-short'),as_of:c.start_date};
    if(source==='uploaded')r.history=await fileJson('history-file');
    if(observed()){
      r.engine='historical_lots';r.event_year=n('outside-year');r.character=$('observed-character').value;
      r.recipient_tax_st_pct=n('observed-recipient-st');r.recipient_tax_lt_pct=n('observed-recipient-lt');r.estate_tax_cost=n('estate-cost');r.gift_tax_cost=n('gift-cost');
      c.maintenance_equity_to_gross_pct=n('maintenance');
      if(mode==='cohort'){
        c.universe=c.positions.map(p=>p.ticker);c.universe_kind='fixed_research_universe';
        r.samples=n('samples-preset');r.workers=n('workers');
      }
      if(mode==='one_time'){
        if($('compare-year').value)r.compare_year=n('compare-year');
        if($('compare-characters').checked)r.compare_characters=true;
      }
      if(mode==='historical'){
        if($('compare-exposures').checked)r.compare_exposures=true;
        const limits={};
        if($('client-drawdown').value)limits.max_drawdown_pct=n('client-drawdown');
        if($('client-gross').value)limits.max_gross_exposure_pct=n('client-gross');
        if($('client-concentration').value)limits.max_single_name_gross_weight_pct=n('client-concentration');
        if($('client-no-liquidation').checked)limits.forbid_margin_liquidation=true;
        const date=$('client-liquidity-date').value, amount=$('client-liquidity-amount').value;
        if(Boolean(date)!==Boolean(amount))throw Error('Enter both the client cash need amount and date.');
        if(date)limits.liquidity_need={date,amount:Number(amount)};
        if(Object.keys(limits).length)r.client_limits=limits;
      }
      if(mode==='exits'){
        const date=$('liquidity-date').value, amount=$('liquidity-amount').value;
        if(Boolean(date)!==Boolean(amount))throw Error('Enter both the requested cash amount and date.');
        if(date)r.liquidity_need={date,amount:Number(amount)};
      }
    }
    if(mode==='cohort'&&!observed()) {
      if($('members-file').files[0])r.memberships=parseMembership(await $('members-file').files[0].text());
      else if(source!=='synthetic')throw Error('Upload the documented historical membership CSV for a non-synthetic cohort.');
    }
    return r;
  }
  function table(title,rows,cols,note='') {
    const colors={index:'var(--index)',long_only_di:'var(--di)',core_130_30:'var(--core)',harvest:'var(--core)',no_harvest:'var(--di)',benchmark:'var(--index)'};
    return `<div class="panel table-panel"><h3>${esc(title)}</h3><p>${esc(note)}</p><div class="table-scroll"><table><thead><tr>${cols.map(c=>'<th scope="col">'+esc(c[1])+'</th>').join('')}</tr></thead><tbody>${rows.map(row=>'<tr>'+cols.map(([key,label,fmt])=>{
      const value=esc(fmt?fmt(row[key],row):row[key]);
      return '<td>'+(key==='strategy'?`<span class="strategy-name" style="--strategy:${colors[row[key]]||'var(--ink)'}">${value}</span>`:value)+'</td>';
    }).join('')+'</tr>').join('')}</tbody></table></div></div>`;
  }
  function cards(items){return '<div class="cards">'+items.map(([label,value,note])=>`<div class="card"><small>${esc(label)}</small><strong>${esc(value)}</strong><p>${esc(note)}</p></div>`).join('')+'</div>';}
  function details(title,body){return '<details class="result-details"><summary>'+esc(title)+'</summary>'+body+'</details>';}
  function policyLabel(value){return value.replace(' full-portfolio exit',' portfolio exit').replace('3-year extension reduction + final sale','Reduce extension, then sell');}
  function seriesChart(title,lines,formatX,formatY,note) {
    const points=lines.flatMap(line=>line.points),values=points.map(p=>p.y).filter(Number.isFinite);
    if(!values.length)return '';
    const xs=points.map(p=>p.x);
    const minX=Math.min(...xs), maxX=Math.max(...xs), minY=Math.min(...values), maxY=Math.max(...values);
    const height=maxY-minY, lo=height?minY:minY-.5, hi=height?maxY:maxY+.5;
    const x=value=>95+(value-minX)/(maxX-minX||1)*615;
    const y=value=>180-(value-lo)/(hi-lo)*155;
    const yTicks=Array.from({length:5},(_,i)=>lo+(hi-lo)*i/4);
    const xTicks=minX===maxX?[minX]:[minX,(minX+maxX)/2,maxX];
    function trace(line) {
      let penDown=false, path='';
      for(const point of line.points) {
        if(!Number.isFinite(point.y)){penDown=false;continue;}
        path+=(penDown?' L':' M')+x(point.x)+','+y(point.y);
        penDown=true;
      }
      const markers=line.points.length<=60?line.points.filter(p=>Number.isFinite(p.y)).map(p=>
        '<circle cx="'+x(p.x)+'" cy="'+y(p.y)+'" r="2" fill="'+line.color+'"/>').join(''):'';
      return '<path fill="none" stroke="'+line.color+'" stroke-width="2" d="'+path+'"/>'+markers;
    }
    return '<div class="panel chart-panel"><h3>'+esc(title)+'</h3><svg class="chart" viewBox="0 0 725 216" role="img" aria-label="'+esc(title)+'">'+
      yTicks.map(t=>'<line x1="95" y1="'+y(t)+'" x2="710" y2="'+y(t)+'" stroke="#e8edf3"/><text x="88" y="'+(y(t)+4)+'" text-anchor="end">'+esc(formatY(t))+'</text>').join('')+
      lines.map(trace).join('')+xTicks.map((t,i)=>'<text x="'+x(t)+'" y="205" text-anchor="'+['start','middle','end'][i]+'">'+esc(formatX(t))+'</text>').join('')+
      '</svg><div class="legend series-legend">'+lines.map(line=>'<span data-series-color="'+line.color.slice(1)+'">'+esc(line.name)+'</span>').join('')+
      '</div><p class="note">'+esc(note)+'</p></div>';
  }
  const cohortPageSize=50;
  function showTablePage(element,title,rows,columns,page,note,isCohort=false) {
    const totalPages=Math.ceil(rows.length/cohortPageSize);
    const first=page*cohortPageSize, end=Math.min(first+cohortPageSize,rows.length);
    element.innerHTML=table(title,rows.slice(first,end),columns,rows.length?
      `${first+1}–${end} of ${number(rows.length)} rows. ${note}`:'No rows to display.');
    if(totalPages<=1)return;
    element.insertAdjacentHTML('beforeend','<div class="paging"><button type="button" data-page="prev">Previous</button><span role="status">Page '+(page+1)+' of '+totalPages+'</span><button type="button" data-page="next">Next</button></div>');
    const previous=element.querySelector('[data-page="prev"]'), next=element.querySelector('[data-page="next"]');
    if(isCohort){previous.id='prev-page';next.id='next-page';}
    previous.disabled=page===0;
    next.disabled=page+1===totalPages;
    function changePage(delta) {
      const start=performance.now();
      showTablePage(element,title,rows,columns,page+delta,note,isCohort);
      const moved=element.querySelector(`[data-page="${delta>0?'next':'prev'}"]`);
      (moved.disabled?element.querySelector('button[data-page]:not(:disabled)'):moved).focus();
      performance.clearMeasures('p107-study-page');
      performance.measure('p107-study-page',{start});
    }
    previous.addEventListener('click',()=>changePage(-1));
    next.addEventListener('click',()=>changePage(1));
  }
  function showCohortPage(rows) {
    showTablePage($('cohort-page'),'Sampled portfolios',rows,[
      ['sample_id','Draw'],['status','Status',v=>v||'completed'],['long_names','Long stocks',v=>v?.join(', ')],
      ['short_names','Short stocks',v=>v?.join(', ')],['after_tax_terminal_wealth','After-tax wealth',money],
      ['incremental_wealth_vs_benchmark','Vs benchmark',money],['harvesting_benefit','Vs matched control',money],
      ['error','Failure reason']
    ],0,'Export includes all processed rows.',true);
  }
  function cohortOutput(r) {
    const processed=r.processed_count??r.rows.length, failed=r.failed_count??0;
    const completed=r.completed_count??processed-failed, interval=r.conditional_win_interval;
    const intervalNote=interval?.lower!=null?
      `${percent(interval.confidence)} conditional interval ${percent(interval.lower)}–${percent(interval.upper)}`:
      'Completed draws in this historical sample';
    let html='';
    if(r.cancelled)html+='<p class="notice partial-note">Partial results · cancellation left '+number(r.draws-processed)+' requested portfolios unprocessed.</p>';
    html+=cards([['Median vs benchmark',money(r.median_delta),'Mean '+money(r.mean_delta)],
      ['Win share among completed draws',percent(r.conditional_win_fraction??(completed?r.benchmark_win_fraction*r.draws/completed:null)),intervalNote],
      ['5th–95th percentile',r.p05_delta==null?'—':money(r.p05_delta)+' to '+money(r.p95_delta),'After-tax wealth differences for completed draws']]);
    html+=table('Sampling coverage',[{requested:r.draws,processed,completed,failed,unique:r.unique_portfolio_count}],[
      ['requested','Requested',number],['processed','Processed',number],['completed','Succeeded',number],
      ['failed','Failed',number],['unique','Unique portfolios',v=>v==null?'—':number(v)]
    ],`Seed ${r.seed}. Formation ${r.formation_date}. The fixed-universe win share describes this historical sample. Selection and survivorship bias can persist as sample size grows.`);
    if(r.convergence?.length)html+=seriesChart('Win share as the sample grows',[{name:'Completed-draw win share',color:'#14786e',
      points:r.convergence.map(p=>({x:p.processed_count,y:p.conditional_win_fraction}))}],
      v=>number(Math.round(v)),percent,'Horizontal axis shows processed draws. Failed draws are counted separately.');
    if(r.failure_reasons?.length)html+=details('Failure reasons',table('Failed draws',r.failure_reasons,[['reason','Reason'],['count','Draws',number]]));
    return html+'<div id="cohort-page"></div>';
  }
  function exposureOutput(r) {
    const run=r.results.harvest;
    if(r.engine!=='historical_lots')return '';
    let html='';
    if(run.daily?.[0]?.net_pct!=null){
      const lines=[
        ['long_pct','Long','#14786e'],['short_pct','Short','#8b7298'],
        ['net_pct','Net','#4465b2'],['gross_pct','Gross','#65748b']
      ].map(([key,name,color])=>({name,color,points:run.daily.map(row=>({
        x:Date.parse(row.date+'T00:00:00Z'),y:row[key]
      }))}));
      html+=seriesChart('Actual exposure over time',lines,v=>new Date(v).toISOString().slice(0,10),pct,
        'Exposure is a percentage of positive account equity at each close. Short exposure shows the size of the short book.');
    }
    const exposureRows=r.exposure_comparison??r.rows.map(row=>({label:labels[row.strategy],...row}));
    if(!r.decision)html+=table('Wealth and risk across strategies',exposureRows,[
      ['label','Strategy'],['terminal_after_tax_wealth','After-tax wealth',money],
      ['total_taxes','Taxes paid',money],['total_financing_and_fees_net_rebate','Net costs',money],
      ['annualized_tracking_error_pct','Tracking error vs Index',pct],['annualized_volatility_pct','Annualized volatility',pct],
      ['max_drawdown_pct','Max drawdown',pct],['max_single_name_gross_weight_pct','Largest single position',pct],
      ['margin_liquidations','Margin liquidations',v=>v==null?'—':number(v)],['failure_reason','Failure reason']
    ],'Volatility and drawdown use investor wealth after modeled costs and taxes, adjusted for outside cash flows. Concentration is measured as a share of gross exposure.');
    html+=details('Replacement holdings and cash',table('Rebalancing diagnostics',r.rows.filter(row=>row.status!=='unavailable'),[
      ['strategy','Strategy',x=>labels[x]||x],['idle_cash_calendar_days','Calendar days with uninvested cash',number],
      ['replacement_position_days','Replacement position-days',number],['replacement_transaction_cost','Replacement trading costs',money],
      ['max_post_rebalance_deviation_pct','Largest exposure deviation (pp)',number]
    ],'Overlapping replacements each add their own position-days.'));
    const holdingDays=Object.entries(run.replacement_holding_calendar_days||{}).map(([ticker,days])=>({ticker,days}));
    if(holdingDays.length)html+=details('Replacement holding periods',table('Core 130/30 replacement holdings',holdingDays,[
      ['ticker','Replacement ticker'],['days','Calendar days held',number]
    ]));
    const margins=Object.entries(r.results).flatMap(([strategy,value])=>(value.events||[])
      .filter(event=>event.event==='margin_liquidation').map(event=>({strategy,...event})));
    if(margins.length)html+=details('Margin events',table('Maintenance liquidations',margins,[
      ['strategy','Strategy',x=>labels[x]||x],['date','Date'],['trigger_equity','Equity',money],
      ['trigger_gross','Gross exposure',money],['trigger_equity_to_gross_pct','Equity / gross',pct],
      ['maintenance_threshold_pct','Threshold',pct],['liquidation_fees','Liquidation fees',money]
    ]));
    return html;
  }
  function decisionOutput(decision) {
    if(!decision)return '';
    const {rows,leaders,leader_comparisons:comparisons,window:period}=decision;
    const strategy=name=>labels[name]||name;
    const leader=leaders.length?leaders.map(strategy).join(', '):'No strategy met the limits';
    const winning=rows.find(row=>row.strategy===leaders[0]);
    const stamp=`${period.start} to ${period.end} · ${number(period.sessions)} sessions`;
    const cashNeed=decision.limits?.liquidity_need;
    const contributions={
      price_pnl:'Price P&L',net_dividends:'Net dividends',net_costs:'Costs',cash_taxes:'Cash taxes',
      outside_proceeds:'Outside proceeds',initial_cash:'Initial cash'
    };
    let html=table('Client limits and historical outcomes',rows,[
      ['strategy','Strategy',strategy],['eligibility','Eligibility'],['terminal_after_tax_wealth','After-tax wealth',money],
      ['total_taxes','Taxes paid',money],['net_costs','Net costs',money],['tracking_error_pct','Tracking error',pct],
      ['annualized_volatility_pct','Volatility',pct],['max_drawdown_pct','Max drawdown',pct],
      ['max_gross_exposure_pct','Max gross exposure',pct],['max_single_name_gross_weight_pct','Largest single position',pct],
      ['margin_liquidations','Margin liquidations',v=>v==null?'—':number(v)],['reasons','Limit or failure',v=>v?.join(' ')]
    ],`${stamp}. ${winning?'Highest terminal wealth among eligible strategies · '+leader+' · '+money(winning.terminal_after_tax_wealth):leader}`+
      (cashNeed?'. Wealth and risk reflect the cash need scenario.':''));
    if(cashNeed)html+=details('Cash funding by strategy',table('Cash need assessment',rows,[
      ['strategy','Strategy',strategy],['liquidity_status','Funding status'],['liquidity_execution_date','Execution date'],
      ['liquidity_funded','Funded',money],['liquidity_shortfall','Shortfall',money],
      ['reasons','Limit or failure',v=>v?.join(' ')]
    ],`${money(cashNeed.amount)} requested for ${cashNeed.date}. Cash raised remains in investor cash at zero yield.`));
    const summaries=Object.entries(comparisons).map(([name,value])=>({strategy:name,...value}));
    if(summaries.length)html+=table('What drove the lead',summaries,[
      ['strategy','Strategy',strategy],['wealth_delta','Wealth gap vs Index',money],
      ['largest_contribution','Largest contribution',(key,row)=>key?contributions[key]+' '+money(row.contributions[key]):'—'],
      ['risk_delta','Drawdown difference (pp)',v=>v?.max_drawdown_pct==null?'—':number(v.max_drawdown_pct)],
      ['risk_delta','Volatility difference (pp)',v=>v?.annualized_volatility_pct==null?'—':number(v.annualized_volatility_pct)],
      ['risk_delta','Gross exposure difference (pp)',v=>v?.max_gross_exposure_pct==null?'—':number(v.max_gross_exposure_pct)]
    ],'Differences compare the same dates and outside cash flows.');
    if(decision.limitations?.length)html+=details('Scope of this comparison','<ul class="limits">'+decision.limitations.map(note=>'<li>'+esc(note)+'</li>').join('')+'</ul>');
    return html;
  }
  const searchStatus={
    all_sampled_ahead:'Core ahead at each test point',all_sampled_behind:'Core behind at each test point',
    tied_at_all_grid_points:'Tied at each test point',incomplete:'Some test points failed',
    unresolved_sign_change:'Sign change with unresolved threshold'
  };
  function gainOutput(r) {
    let html='';
    const lines=r.searches.filter(s=>s.curve?.length).map((s,i)=>({
      name:'Core vs '+labels[s.comparator],color:['#14786e','#8b7298'][i],points:s.curve.map(p=>({x:p.gain,y:p.delta}))
    }));
    if(lines.length)html+=seriesChart('After-tax wealth gap by outside gain',lines,money,money,
      'Positive gaps favor Core 130/30 at the tested gain. Gaps in the lines indicate failed evaluations.');
    if(r.comparison_rows?.length)html+=details('Additional years and gain characters',table('Sensitivity at the four gain amounts',r.comparison_rows,[
      ['event_year','Gain year'],['character','Character',v=>v.toUpperCase()],['outside_gain','Gain',money],
      ['strategy','Strategy',v=>labels[v]||v],['terminal_after_tax_wealth','After-tax wealth',money],
      ['incremental_wealth_vs_index','Vs Index',money],['error','Failure reason']
    ]));
    if(r.gain_gap_changes?.length)html+=details('Why the advantage changes',table('Change between consecutive gain amounts',r.gain_gap_changes,[
      ['comparator','Comparison',v=>labels[v]||v],['from_gain','From',money],['to_gain','To',money],['gap_change','Change in wealth gap',money],
      ['price_and_dividend_change','Price P&L and dividends',money],['cost_contribution_change','Costs',money],['tax_contribution_change','Cash taxes',money]
    ]));
    return html;
  }
  function wealthChart(runs) {
    const colors={harvest:'#14786e',no_harvest:'#8b7298',benchmark:'#65748b',long_only_di:'#4465b2'};
    const lines=Object.entries(runs).filter(([,run])=>run.daily?.length).map(([key,run])=>({
      name:labels[key],color:colors[key],
      points:run.daily.map(row=>({x:Date.parse(row.date+'T00:00:00Z'),y:row.total_investor_wealth}))
    }));
    const date=value=>new Date(value).toISOString().slice(0,10);
    const compactMoney=value=>Math.abs(value)>=1000000?'$'+number(value/1000000)+'M':'$'+number(value/1000)+'k';
    return seriesChart('Investor wealth over time',lines,date,compactMoney,
      'The final point includes liquidation and taxes. Matched strategies share the outside proceeds schedule.');
  }
  function zeroGainAudit(audit) {
    const components={
      initial_cash:'Initial cash', outside_gain_proceeds:'Outside proceeds',
      long_price_pnl:'Long price P&L', short_price_pnl:'Short price P&L',
      long_dividends:'Long dividend income', short_dividends:'Short payments in lieu',
      financing:'Financing', borrow:'Stock borrow', management:'Management fees',
      advisor:'Advisory fees', transactions:'Trading costs', rebate:'Collateral rebate',
      prior_capital_tax:'Capital tax before final settlement',
      final_capital_settlement:'Capital tax settled at exit', other_taxes:'Other cash taxes',
      terminal:'Terminal after-tax wealth'
    };
    const strategies=[
      ['index','Index',money],['long_only_di','Long-only basket',money],
      ['no_harvest','130/30 without harvesting',money],['core_130_30','130/30 with harvesting',money]
    ];
    const terminal=Object.fromEntries(Object.entries(audit.diagnostics).map(
      ([name,value])=>[name,value.terminal_after_tax_wealth]
    ));
    const rows=[...audit.rows,{component:'terminal',...terminal,
      vs_index:audit.terminal_deltas.index,vs_no_harvest:audit.terminal_deltas.no_harvest}];
    const driverNote=['vs_index','vs_no_harvest'].map((key,i)=>{
      const driver=audit.rows.reduce((a,b)=>Math.abs(b[key])>Math.abs(a[key])?b:a);
      return 'Largest contribution vs '+(i?'matched control':'Index')+' is '+
        components[driver.component]+' ('+money(driver[key])+').';
    }).join(' ');
    let html=table('Zero outside gain · wealth bridge',rows,
      [['component','Signed contribution',x=>components[x]],...strategies,
        ['vs_index','Core minus Index',money],['vs_no_harvest','Core minus matched control',money]],
      'Portfolio trades can still realize taxable gains when outside gain is zero. '+driverNote+
      ' The matched gap includes replacement returns, trades, costs and taxes. Capital tax settled at exit includes any outstanding capital tax paid in the final settlement.');
    const diagnostics=Object.entries(audit.diagnostics).map(([strategy,values])=>({strategy,...values}));
    html+=details('Zero outside gain · losses and reconciliation',table('Tax and ledger checks',diagnostics,[
      ['strategy','Strategy',x=>x==='no_harvest'?'130/30 without harvesting':labels[x]],
      ['realized_st_gain','Realized ST gains',money],['realized_lt_gain','Realized LT gains',money],
      ['loss_used_st','ST losses used',money],['loss_used_lt','LT losses used',money],
      ['tax_offset_from_losses','Capital tax offset on recorded gains',money],
      ['remaining_carry_st','Unused ST carry',money],['remaining_carry_lt','Unused LT carry',money],
      ['reconciliation_error','Wealth bridge residual',number],['max_daily_wealth_error','Max daily wealth residual',number]
    ],'The capital tax offset holds recorded gains fixed. Only taxes actually paid enter the wealth bridge. Unused carry has no terminal cash value.'));
    return html;
  }
  function render(r) {
    const synthetic=r.data_label.toLowerCase().includes('synthetic');
    $('result-label').textContent=r.engine==='historical_lots'?r.data_label:['exits','one_time'].includes(mode)?'Annual scenario':synthetic?'Synthetic data · not market history':'Historical input · review provenance';
    $('result-label').classList.toggle('synthetic',synthetic);
    const pages=[];
    function pagedTable(title,rows,columns) {
      const id='ledger-page-'+pages.length;
      pages.push({id,title,rows,columns});
      return '<div id="'+id+'"></div>';
    }
    let html='';
    if(mode==='exits') {
      const selected=strategyView==='all'?'core_130_30':strategyView;
      const selectedRows=r.rows.filter(x=>x.strategy===selected),rows=strategyView==='all'?r.rows:selectedRows;
      const full=selectedRows.find(x=>x.policy==='Full sale'),staged=selectedRows.find(x=>x.policy==='3-year full-portfolio exit'),death=selectedRows.find(x=>x.policy==='Hold until death');
      const exitWealth=row=>row?.terminal_after_tax_wealth==null?'Unavailable':money(row.terminal_after_tax_wealth);
      html+='<div class="result-controls"><label>Strategy<select id="strategy-view">'+['core_130_30','index','long_only_di','all'].map(s=>`<option value="${s}"${s===strategyView?' selected':''}>${labels[s]||'All strategies'}</option>`).join('')+'</select></label><span>'+esc(labels[selected])+' · after-tax wealth at the same horizon</span></div>';
      html+=cards([['Full sale',exitWealth(full),full?.failure_reason||'Includes outside cash and final taxes'],['3-year portfolio exit',exitWealth(staged),staged?.failure_reason||'Sale proceeds remain in cash'],['Hold until death',exitWealth(death),death?.failure_reason||'Uses the stated basis adjustment']]);
      const columns=[['policy','Exit policy',policyLabel]];
      if(strategyView==='all')columns.push(['strategy','Strategy',x=>labels[x]]);
      columns.push(['terminal_after_tax_wealth','After-tax wealth',money],['difference_vs_full_sale','Vs full sale',money],['incremental_wealth_vs_index','Vs Index',money]);
      if(rows.some(row=>row.failure_reason))columns.push(['failure_reason','Unavailable reason']);
      html+=table('Exit policies',rows,columns,'Vs full sale compares the same strategy. Vs Index compares the same exit policy. Gift rows show combined donor and recipient wealth.');
      const liquidity=rows.filter(x=>x.liquidity_requested!=null);
      if(liquidity.length)html+=table('Sudden cash need',liquidity,[
        ['strategy','Strategy',x=>labels[x]],['liquidity_execution_date','Execution date'],
        ['liquidity_requested','Requested',money],['liquidity_funded','Cash raised',money],
        ['liquidity_shortfall','Shortfall',money],['liquidity_sale_proceeds','Net liquidation proceeds',money]
      ],'The model keeps withdrawals in investor cash at zero yield and settles recorded taxes by the common terminal date.');
      if(r.unavailable_policies?.length)html+=details('Unavailable policies',table('Insufficient history',r.unavailable_policies,[
        ['policy','Policy',policyLabel],['reason','Reason']
      ]));
      html+=details('Taxes and costs',table('Cumulative amounts',rows,[['policy','Exit policy',policyLabel],['strategy','Strategy',x=>labels[x]],['cumulative_total_tax','Total taxes',money],['cumulative_net_costs','Net costs',money]]));
      html+=details('Annual ledger',table('Tax settlements',r.annual.filter(x=>strategyView==='all'||x.strategy===selected),r.engine==='historical_lots'?[['policy','Policy',policyLabel],['strategy','Strategy',x=>labels[x]],['year','Tax year'],['payment_date','Payment'],['realized_st_loss','ST losses after wash adjustments',money],['realized_lt_loss','LT losses after wash adjustments',money],['tax','Donor capital tax',money]]:[['policy','Policy',policyLabel],['strategy','Strategy',x=>labels[x]],['year','Year'],['nav_start','Starting NAV',money],['partial_exit_proceeds','Sale proceeds to cash',money],['net_equity_basis_pre_exit','Remaining basis',money],['actual_capital_tax','Capital tax',money]]));
    } else if(mode==='one_time') {
      const million=r.rows.find(x=>x.strategy==='core_130_30'&&x.outside_gain===1000000);
      html+=cards(r.searches.map(s=>['Break-even · Core vs '+labels[s.comparator],
        s.roots_usd.length?s.roots_usd.map(money).join(', '):(searchStatus[s.reason]||'No crossing'),
        `${s.event_year} ${s.character.toUpperCase()} gain. Search ${money(s.minimum_usd??0)}–${money(s.maximum_usd??5000000)}.`
      ]).concat([['Core vs Index · $1M gain',money(million?.incremental_wealth_vs_index),'Difference in terminal after-tax wealth']]));
      const amounts=[...new Set(r.rows.map(x=>x.outside_gain))];
      const rows=amounts.map(amount=>{
        const by=Object.fromEntries(r.rows.filter(x=>x.outside_gain===amount).map(x=>[x.strategy,x.terminal_after_tax_wealth]));
        return {outside_gain:amount,...by,vs_index:difference(by.core_130_30,by.index),vs_di:difference(by.core_130_30,by.long_only_di)};
      });
      html+=table('Wealth by outside gain',rows,[['outside_gain','One-time gain',money],['index','Index',money],['long_only_di','Long-only basket',money],['core_130_30','Core 130/30',money],['vs_index','Core vs Index',money],['vs_di','Core vs basket',money]],'The same gain proceeds enter each strategy. Compare the differences between strategies, not balances across different gain amounts.');
      if(r.zero_gain_audit)html+=zeroGainAudit(r.zero_gain_audit);
      const taxColumns=[['outside_gain','Outside gain',money],['strategy','Strategy',x=>x==='no_harvest'?'130/30 without harvesting':labels[x]],['cumulative_total_tax','Total taxes',money]];
      if(r.engine==='historical_lots')taxColumns.push(
        ['cumulative_loss_used_st','ST loss used',money],['cumulative_loss_used_lt','LT loss used',money],
        ['remaining_carry_st','Unused ST carry',money],['remaining_carry_lt','Unused LT carry',money],
        ['cumulative_tax_offset_from_losses','Capital tax offset',money],['error','Failure reason']);
      html+=details('Tax totals',table('Taxes by scenario',r.rows,taxColumns));
      html+=gainOutput(r);
      html+=details('Break-even search details','<pre class="scope-json">'+esc(JSON.stringify(r.searches.map(({curve,...s})=>s),null,2))+'</pre>');
    } else if(mode==='historical') {
      const run=r.results.harvest, h=run.summary;
      html+=cards([['Harvest + rebalance',money(h?.terminal_after_tax_wealth),run.error||'Terminal wealth after all modeled taxes'],['Harvesting policy effect',money(r.harvesting_benefit),'Gap vs matched control includes replacement returns, trades, costs and taxes'],['Difference vs benchmark',money(h?.incremental_wealth_vs_benchmark),'Stock selection and leverage also contribute']]);
      const matchedColumns=[['strategy','Strategy',x=>labels[x]],['terminal_after_tax_wealth','After-tax wealth',money],['total_taxes','All taxes',money],['total_financing_and_fees_net_rebate','Net costs',money],['cumulative_harvested_losses','Harvested losses',money],['remaining_carry_st','Unused ST carry',money]];
      if(r.rows.some(row=>row.failure_reason))matchedColumns.push(['failure_reason','Unavailable reason']);
      html+=table('Matched comparisons',r.rows,matchedColumns);
      html+=decisionOutput(r.decision);
      html+=wealthChart(r.results);
      html+=exposureOutput(r);
      if(h){
        html+=details('Annual tax ledger',table('Tax utilization',run.annual,[['year','Year'],['realized_st_loss','Realized ST losses',money],['realized_lt_loss','Realized LT losses',money],['loss_used_st','ST losses used',money],['loss_used_lt','LT losses used',money],['tax','Capital tax',money]]));
        if(r.engine==='historical_lots')html+=details('Wash-sale deferrals',pagedTable('Quantity-matched losses',run.wash_matches,[['sale_date','Loss sale'],['replacement_date','Replacement acquisition'],['ticker','Ticker'],['side','Side'],['shares','Matched shares',number],['loss_deferred','Loss added to replacement basis',money]]));
        html+=details('Trades and replacements',pagedTable('Trade ledger',run.trades,[['date','Date'],['ticker','Ticker'],['side','Side'],['reason','Reason',v=>v.replaceAll('_',' ')],['shares','Shares',number],['fee','Fee',money]]));
        html+=details('Exposure, financing and cash',pagedTable('Daily ledger',run.daily,[['date','Date'],['long_pct','Long %',number],['short_pct','Short %',number],['net_pct','Net %',number],['gross_pct','Gross %',number],['free_cash','Free cash',money],['debt','Financing debt',money],['investor_side_cash','Outside / investor cash',money],['active_substitutes','Temporary positions',v=>v.join(', ')] ]));
      }
    } else {
      html+=cohortOutput(r);
    }
    html+=details('Assumptions and limitations','<ul class="limits">'+r.warnings.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>');
    html+=details('Run details','<pre class="scope-json">'+esc(JSON.stringify({config:r.request.config,data:r.data_metadata,metadata:r.metadata},null,2))+'</pre>');
    $('output').innerHTML=html;$('output').classList.remove('dirty');
    for(const {id,title,rows,columns} of pages)showTablePage($(id),title,rows,columns,0,'Export includes the full ledger.');
    if(mode==='cohort')showCohortPage(r.rows);
    $('download').disabled=false;
    if($('strategy-view'))$('strategy-view').addEventListener('change',event=>{if(!busy){strategyView=event.target.value;render(lastResult);}});
  }
  async function readResponse(url, options) {
    const response=await fetch(url,options);
    const data=await response.json();
    if(!response.ok)throw Error(data.error||'The study could not finish.');
    return data;
  }
  function updateJobProgress(job) {
    const progress=$('job-progress');
    progress.max=job.total;
    progress.value=job.completed;
    const pending=job.status==='cancelling'?'Cancelling… ':job.status==='queued'?'Queued. ':'';
    $('status').textContent=pending+`${number(job.completed)} / ${number(job.total)} processed · ${number(job.succeeded)} succeeded · ${number(job.failed)} failed · ${number(job.elapsed_seconds)} s`;
  }
  async function runInBackground(options) {
    const jobs='/api/studies/jobs';
    let job=await readResponse(jobs,options);
    const url=jobs+'/'+encodeURIComponent(job.job_id);
    activeJob=url;
    $('job-controls').hidden=false;
    $('cancel-run').disabled=false;
    updateJobProgress(job);
    while(['queued','running','cancelling'].includes(job.status)){
      await new Promise(resolve=>setTimeout(resolve,750));
      job=await readResponse(url);
      updateJobProgress(job);
    }
    $('cancel-run').disabled=true;
    if(job.status==='failed')throw Error(job.error||'The background study failed.');
    $('status').textContent='Loading study results…';
    return {result:await readResponse(url+'/result'),elapsed:job.elapsed_seconds};
  }
  $('cancel-run').addEventListener('click',async ()=>{
    const url=activeJob;
    if(!url)return;
    $('cancel-run').disabled=true;
    try {
      await readResponse(url+'/cancel',{method:'POST'});
    } catch(error) {
      if(activeJob!==url)return;
      $('error').textContent=error.message;$('error').hidden=false;
      $('cancel-run').disabled=false;
    }
  });
  $('study-form').addEventListener('submit',async event=>{
    event.preventDefault();if(busy||!base)return;busy=true;$('run').disabled=true;$('download').disabled=true;$('error').hidden=true;
    if($('strategy-view'))$('strategy-view').disabled=true;
    if(lastResult)$('output').classList.add('dirty');
    const enabled=[...$('study-form').querySelectorAll('input,select,textarea')].filter(el=>!el.disabled);
    enabled.forEach(el=>el.disabled=true);
    $('status').textContent='Running calculations…';
    try {
      const payload=await request();
      const options={method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)};
      const {result:r,elapsed}=payload.mode==='cohort'&&payload.engine==='historical_lots'?
        await runInBackground(options):{result:await readResponse('/api/studies/run',options)};
      lastResult=r;
      const start=performance.now();
      render(r);
      $('status').textContent=(r.cancelled?'Partial results ready to export.':'Results ready to export.')+
        (elapsed==null?'':` Elapsed ${number(elapsed)} s.`);
      performance.clearMeasures('p107-study-render');
      performance.measure('p107-study-render',{start});
      if(window.matchMedia('(max-width:700px)').matches)$('results').scrollIntoView({behavior:'auto',block:'start'});
    } catch(error) {$('error').textContent=error.message;$('error').hidden=false;$('status').textContent='Please check the inputs and try again.';}
    finally {
      activeJob=null;$('job-controls').hidden=true;
      enabled.forEach(el=>el.disabled=false);busy=false;$('run').disabled=false;
    }
  });
  $('study-form').addEventListener('input',markDirty);$('study-form').addEventListener('change',markDirty);
  $('data-source').addEventListener('change',sourceFields);
  $('model-basis').addEventListener('change',()=>{if(!busy){savePositions();applyPreset();setMode(mode);}});
  document.querySelectorAll('[data-mode], [data-study-group="scenarios"]').forEach(button=>button.addEventListener('click',()=>{
    const next=button.dataset.mode||scenarioMode;
    if(!busy&&base&&mode!==next)setMode(next);
  }));
  $('reset').addEventListener('click',()=>{if(!busy)reset();});
  $('download').addEventListener('click',()=>{if(lastResult)window.location.href='/api/studies/download/'+lastResult.run_id;});
  fetch('/api/studies/defaults').then(r=>{if(!r.ok)throw Error('Could not load the examples.');return r.json();}).then(r=>{base=r;applyPreset();setMode(mode);$('run').disabled=false;}).catch(e=>{$('error').hidden=false;$('error').textContent=e.message;});
})();

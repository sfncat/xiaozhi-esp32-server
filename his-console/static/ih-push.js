"use strict";

/* 推送页（R1.4 阶段 1 占位；R4.2 上线规则表单）。 */

window.CPAGES = window.CPAGES || {};
CPAGES.push = {
  async render(root) {
    const { esc } = window.H;
    $("stamp").textContent = "";
    root.innerHTML = `
      <section class="blk">
        <h4>推送规则（阶段 4 上线）</h4>
        <p>四路推送（展览雷达 / 游戏速报 / 活动速报 / 摩天轮折扣）迁移进 IH 后，
           这里可以管理：什么时候推、选哪些条目、做成什么卡；并查看发送记录。</p>
        <p class="tiny">当前四路推送仍走既有定时链路，行为不变；本页先占位。</p>
      </section>
      <section class="blk">
        <h4>现阶段在哪里看发送情况</h4>
        <ul class="tiny">
          <li>发送账本与今日成败：见「总览」页与 IH 发送账本（ deliveries ）；</li>
          <li>发出流水：见「流水」页的「发出」栏；</li>
          <li>旧推送定时器与手动推卡：见「运维」页的「通知出口」分组。</li>
        </ul>
      </section>`;
  },
};

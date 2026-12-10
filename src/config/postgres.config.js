const { Sequelize } = require("sequelize");
const config = require("./app.config");

const poolMax = Math.max(
  5,
  Math.min(60, Number.parseInt(process.env.DB_POOL_MAX || "25", 10) || 25),
);
const poolMin = Math.max(
  0,
  Math.min(poolMax, Number.parseInt(process.env.DB_POOL_MIN || "2", 10) || 2),
);

const sequelize = new Sequelize(
  config.db.name,
  config.db.user,
  config.db.password,
  {
    host: config.db.host,
    port: config.db.port,
    dialect: "postgres",
    logging: false,
    pool: {
      max: poolMax,
      min: poolMin,
      acquire: 30000,
      idle: 10000,
      evict: 1000,
    },
  }
);

module.exports = sequelize;

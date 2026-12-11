# 

```
.
├── backend
│   ├── config.py
│   ├── Dockerfile
│   ├── main.py
│   ├── README.md
│   ├── requirements.txt
│   ├── schemas.py
│   ├── services
│   │   ├── app_monitor.py
│   │   └── database_monitor.py
│   └── state
│       └── app_endpoints.json
├── cloud
│   ├── aws
│   │   ├── bootstrap
│   │   ├── helpers.sh
│   │   ├── init_tf.sh
│   │   ├── main
│   │   ├── manage_provider.sh
│   │   ├── README.md
│   │   ├── runner.sh
│   │   ├── setup.env
│   │   ├── setup.env.example
│   │   ├── SETUP.md
│   │   ├── store
│   │   └── switch_account.sh
│   └── README.md
├── codebase
│   ├── evidence
│   │   ├── architecture.json
│   │   ├── drift.json
│   │   ├── filesystem_drift.json
│   │   ├── filesystem.json
│   │   ├── filesystem_older.json
│   │   ├── inventory.json
│   │   ├── metrics.prom
│   │   ├── security.json
│   │   └── validation.json
│   ├── lib
│   │   ├── json.sh
│   │   └── runtime.sh
│   ├── README.md
│   └── runners
│       ├── architecture.sh
│       ├── discovery.sh
│       ├── Dockerfile
│       ├── drift.sh
│       ├── filesystem_drift.sh
│       ├── filesystem.sh
│       ├── metrics.sh
│       ├── README.md
│       ├── requirements.txt
│       ├── runner.sh
│       ├── security.sh
│       ├── src
│       ├── start.sh
│       └── validation.sh
├── docker-compose.yml
├── docs
│   └── structure.md
├── exporters
│   ├── github
│   │   ├── Dockerfile
│   │   ├── README.md
│   │   ├── requirements.txt
│   │   └── src
│   ├── gitops
│   │   ├── Dockerfile
│   │   ├── README.md
│   │   ├── requirements.txt
│   │   └── src
│   └── README.md
├── frontend
│   ├── Dockerfile
│   ├── eslint.config.js
│   ├── index.html
│   ├── nginx.conf
│   ├── package.json
│   ├── package-lock.json
│   ├── public
│   │   ├── favicon.svg
│   │   └── icons.svg
│   ├── README.md
│   ├── src
│   │   ├── App.css
│   │   ├── App.jsx
│   │   ├── assets
│   │   ├── index.css
│   │   ├── main.jsx
│   │   └── services
│   └── vite.config.js
├── gitops.bak
├── observability
│   ├── grafana
│   │   ├── dashboards
│   │   ├── provisioning
│   │   └── README.md
│   ├── prometheus
│   │   ├── alerts.yml
│   │   ├── prometheus.yml
│   │   └── README.md
│   └── README.md
└── README.md
```

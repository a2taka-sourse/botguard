// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title AaveV3BalancerFlashLiquidator (BotGuard Phase 4 Scaffold)
/// @notice Zero-custody, 0%-flashloan Aave v3 liquidator for Arbitrum One with strict key separation.
///         - `owner` (cold/hardware wallet): admin, pause, asset allowlists, executor rotation.
///         - `executor` (hot gas-only wallet, e.g. <= 0.02 ETH): can ONLY trigger `executeLiquidation`.
///         - `PROFIT_VAULT` (immutable cold wallet): receives 100% of liquidation profits atomically.
///         - Reverts atomically if post-swap net profit < `minProfit` (zero principal risk).

interface IERC20 {
    function balanceOf(address account) external view returns (uint256);
    function approve(address spender, uint256 value) external returns (bool);
    function transfer(address to, uint256 value) external returns (bool);
}

interface IBalancerVault {
    function flashLoan(
        address recipient,
        address[] memory tokens,
        uint256[] memory amounts,
        bytes memory userData
    ) external;
}

interface IAaveV3Pool {
    function liquidationCall(
        address collateralAsset,
        address debtAsset,
        address user,
        uint256 debtToCover,
        bool receiveAToken
    ) external;
}

interface ISwapRouter {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    struct ExactInputParams {
        bytes path;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
    }

    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
    function exactInput(ExactInputParams calldata params) external payable returns (uint256 amountOut);
}

contract AaveV3BalancerFlashLiquidator {
    // --- Immutable Arbitrum One Infrastructure ---
    address public immutable BALANCER_VAULT;    // 0xBA12222222228d8Ba445958a75a0704d566BF2C8
    address public immutable AAVE_POOL;         // 0x794a61358D6845594F94dc1DB02A252b5b4814aD
    address public immutable UNISWAP_V3_ROUTER; // 0xE592427A0AEce92De3Edee1F18E0157C05861564
    address public immutable PROFIT_VAULT;      // Cold/hardware wallet (immutable destination)

    // --- Role Separation ---
    address public owner;                       // Cold/hardware wallet
    address public executor;                    // Hot gas-only wallet (no custody, no withdraw)
    bool public paused;
    uint256 private _inFlashLoan;

    // --- On-Chain Asset Allowlists (Blocks thin-pool traps like LUSD at EVM level) ---
    mapping(address => bool) public allowedCollateral;
    mapping(address => bool) public allowedDebt;

    struct LiquidationParams {
        address collateralAsset;
        address debtAsset;
        address borrower;
        uint256 debtToCover;
        uint256 minProfit;       // Minimum net profit in debtAsset units (reverts if unmet)
        uint256 deadline;        // Strict tx expiry timestamp
        uint24 directFee;        // Used when swapPath.length == 0 (e.g. 500 = 0.05%)
        bytes swapPath;          // Non-empty for 2-hop via WETH (e.g. wstETH->WETH->USDC)
        bytes32 intentHash;      // BotGuard policy_gate SHA-256 intentHash for on-chain audit trail
    }

    event LiquidationExecuted(
        address indexed borrower,
        address indexed collateralAsset,
        address indexed debtAsset,
        uint256 debtToCover,
        uint256 netProfit,
        bytes32 intentHash
    );
    event ExecutorUpdated(address indexed oldExecutor, address indexed newExecutor);
    event PausedUpdated(bool paused);
    event AssetAllowlistUpdated(address indexed asset, bool isCollateral, bool allowed);

    error OnlyOwner();
    error OnlyExecutor();
    error OnlyBalancerVault();
    error ContractPaused();
    error ReentrancyGuard();
    error ExpiredDeadline();
    error AssetNotAllowed();
    error InsufficientProfit(uint256 actual, uint256 required);
    error SafeTransferFailed();
    error SafeApproveFailed();

    modifier onlyOwner() {
        if (msg.sender != owner) revert OnlyOwner();
        _;
    }

    modifier onlyExecutor() {
        if (msg.sender != executor) revert OnlyExecutor();
        _;
    }

    constructor(
        address _balancerVault,
        address _aavePool,
        address _uniswapV3Router,
        address _profitVault,
        address _executor,
        address[] memory _initialCollaterals,
        address[] memory _initialDebts
    ) {
        require(
            _balancerVault != address(0) &&
            _aavePool != address(0) &&
            _uniswapV3Router != address(0) &&
            _profitVault != address(0) &&
            _executor != address(0),
            "zero addr"
        );
        BALANCER_VAULT = _balancerVault;
        AAVE_POOL = _aavePool;
        UNISWAP_V3_ROUTER = _uniswapV3Router;
        PROFIT_VAULT = _profitVault;
        owner = msg.sender;
        executor = _executor;

        for (uint256 i = 0; i < _initialCollaterals.length; i++) {
            allowedCollateral[_initialCollaterals[i]] = true;
            emit AssetAllowlistUpdated(_initialCollaterals[i], true, true);
        }
        for (uint256 i = 0; i < _initialDebts.length; i++) {
            allowedDebt[_initialDebts[i]] = true;
            emit AssetAllowlistUpdated(_initialDebts[i], false, true);
        }
    }

    /// @notice Entry point restricted to gas-only hot `executor`.
    function executeLiquidation(LiquidationParams calldata params) external onlyExecutor {
        if (paused) revert ContractPaused();
        if (_inFlashLoan != 0) revert ReentrancyGuard();
        if (block.timestamp > params.deadline) revert ExpiredDeadline();
        if (!allowedCollateral[params.collateralAsset] || !allowedDebt[params.debtAsset]) {
            revert AssetNotAllowed();
        }

        address[] memory tokens = new address[](1);
        tokens[0] = params.debtAsset;
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = params.debtToCover;

        _inFlashLoan = 1;
        IBalancerVault(BALANCER_VAULT).flashLoan(address(this), tokens, amounts, abi.encode(params));
        _inFlashLoan = 0;
    }

    /// @notice Balancer V2 0%-fee flashloan callback.
    function receiveFlashLoan(
        address[] memory tokens,
        uint256[] memory amounts,
        uint256[] memory feeAmounts,
        bytes memory userData
    ) external {
        if (msg.sender != BALANCER_VAULT) revert OnlyBalancerVault();
        if (_inFlashLoan != 1) revert ReentrancyGuard();
        _inFlashLoan = 2;

        LiquidationParams memory p = abi.decode(userData, (LiquidationParams));
        address debtAsset = tokens[0];
        uint256 debtAmount = amounts[0];
        uint256 repayAmount = debtAmount + feeAmounts[0]; // feeAmounts[0] == 0 on Balancer V2

        // 1. Execute Aave v3 liquidation (receive underlying collateral, not aToken)
        _safeApprove(debtAsset, AAVE_POOL, debtAmount);
        IAaveV3Pool(AAVE_POOL).liquidationCall(
            p.collateralAsset,
            debtAsset,
            p.borrower,
            debtAmount,
            false
        );
        _safeApprove(debtAsset, AAVE_POOL, 0);

        // 2. Swap seized collateral -> debtAsset via Uniswap V3 with atomic minOut guard
        if (p.collateralAsset != debtAsset) {
            uint256 colBal = IERC20(p.collateralAsset).balanceOf(address(this));
            _safeApprove(p.collateralAsset, UNISWAP_V3_ROUTER, colBal);
            if (p.swapPath.length == 0) {
                ISwapRouter(UNISWAP_V3_ROUTER).exactInputSingle(
                    ISwapRouter.ExactInputSingleParams({
                        tokenIn: p.collateralAsset,
                        tokenOut: debtAsset,
                        fee: p.directFee,
                        recipient: address(this),
                        deadline: p.deadline,
                        amountIn: colBal,
                        amountOutMinimum: repayAmount + p.minProfit,
                        sqrtPriceLimitX96: 0
                    })
                );
            } else {
                ISwapRouter(UNISWAP_V3_ROUTER).exactInput(
                    ISwapRouter.ExactInputParams({
                        path: p.swapPath,
                        recipient: address(this),
                        deadline: p.deadline,
                        amountIn: colBal,
                        amountOutMinimum: repayAmount + p.minProfit
                    })
                );
            }
            _safeApprove(p.collateralAsset, UNISWAP_V3_ROUTER, 0);
        }

        // 3. Repay Balancer V2 Vault
        uint256 debtBal = IERC20(debtAsset).balanceOf(address(this));
        if (debtBal < repayAmount + p.minProfit) {
            uint256 actualProfit = debtBal > repayAmount ? debtBal - repayAmount : 0;
            revert InsufficientProfit(actualProfit, p.minProfit);
        }
        _safeTransfer(debtAsset, BALANCER_VAULT, repayAmount);

        // 4. Sweep 100% net profit immediately to immutable PROFIT_VAULT (zero idle custody)
        uint256 netProfit = IERC20(debtAsset).balanceOf(address(this));
        if (netProfit > 0) {
            _safeTransfer(debtAsset, PROFIT_VAULT, netProfit);
        }

        emit LiquidationExecuted(
            p.borrower,
            p.collateralAsset,
            debtAsset,
            debtAmount,
            netProfit,
            p.intentHash
        );
    }

    // --- Cold Owner Admin Controls (Executor has zero access) ---
    function setExecutor(address newExecutor) external onlyOwner {
        require(newExecutor != address(0), "zero addr");
        emit ExecutorUpdated(executor, newExecutor);
        executor = newExecutor;
    }

    function setPaused(bool _paused) external onlyOwner {
        paused = _paused;
        emit PausedUpdated(_paused);
    }

    function setAssetAllowed(address asset, bool isCollateral, bool allowed) external onlyOwner {
        if (isCollateral) {
            allowedCollateral[asset] = allowed;
        } else {
            allowedDebt[asset] = allowed;
        }
        emit AssetAllowlistUpdated(asset, isCollateral, allowed);
    }

    /// @notice Sweeps any accidental stray tokens directly to immutable PROFIT_VAULT.
    function sweepStrayToVault(address token) external onlyOwner {
        uint256 bal = IERC20(token).balanceOf(address(this));
        if (bal > 0) {
            _safeTransfer(token, PROFIT_VAULT, bal);
        }
    }

    function _safeTransfer(address token, address to, uint256 value) internal {
        (bool ok, bytes memory data) = token.call(abi.encodeWithSelector(IERC20.transfer.selector, to, value));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) revert SafeTransferFailed();
    }

    function _safeApprove(address token, address spender, uint256 value) internal {
        (bool ok, bytes memory data) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, value));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) revert SafeApproveFailed();
    }
}
